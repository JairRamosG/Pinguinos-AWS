#!/usr/bin/env bash
set -euo pipefail

# Lanza el entrenamiento como tarea Fargate efimera y espera el resultado.
#   ./scripts/local/run-training.sh
#   ./scripts/local/run-training.sh --tag 4f2a9c1
#   ./scripts/local/run-training.sh --config configs/exp_max_depth8.toml

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
STACK="PinguinosStack"

TAG="$(git -C "$ROOT" rev-parse --short HEAD)"
CONFIGS=()
DATA_URI=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --tag)      TAG="${2:?falta el valor de --tag}"; shift 2 ;;
        --config)   CONFIGS+=("${2:?falta el valor de --config}"); shift 2 ;;
        --data-uri) DATA_URI="${2:?falta el valor de --data-uri}"; shift 2 ;;
        *)          echo "ERROR: argumento desconocido: $1" >&2; exit 2 ;;
    esac
done

# Mismo aislamiento de credenciales que build-and-push.sh: el perfil es opcional.
AWS_ARGS=()
if [[ -n "${AWS_PROFILE:-}" ]]; then
    AWS_ARGS=(--profile "$AWS_PROFILE")
fi

REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-$(aws "${AWS_ARGS[@]}" configure get region 2>/dev/null || true)}}"
if [[ -z "$REGION" ]]; then
    echo "ERROR: no se pudo resolver la region de AWS." >&2
    exit 1
fi

aws_() { aws "${AWS_ARGS[@]}" --region "$REGION" "$@"; }

# La imagen tiene que existir ANTES de tocar la task definition: si el tag no
# esta en ECR, ECS falla un minuto despues con un error que no nombra el tag.
if ! aws_ ecr describe-images --repository-name pinguinos/train \
        --image-ids imageTag="$TAG" >/dev/null 2>&1; then
    echo "ERROR: no existe pinguinos/train:${TAG} en ECR." >&2
    echo "Publica la imagen primero: ./scripts/local/build-and-push.sh train" >&2
    exit 1
fi

# El tag es un valor de despliegue: la task definition se versiona con CDK.
# `uv run` activa el venv para que `python3 app.py` encuentre aws-cdk-lib.
# El deploy de entrenamiento tambien reconcilia el topico de alarmas: si el
# email no viaja, CloudFormation borra la suscripcion. Se toma del entorno.
ALARM_CONTEXT=()
if [[ -n "${PENGUINS_ALARM_EMAIL:-}" ]]; then
    ALARM_CONTEXT=(-c alarm_email="$PENGUINS_ALARM_EMAIL")
fi

echo "==> Deploy de la task definition con la imagen ${TAG}"
(cd "$ROOT" && uv run cdk deploy "$STACK" -c image_tag="$TAG" ${ALARM_CONTEXT[@]+"${ALARM_CONTEXT[@]}"})

output() {
    aws_ cloudformation describe-stacks --stack-name "$STACK" \
        --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text
}

CLUSTER="$(output TrainingClusterName)"
TASKDEF="$(output TrainingTaskDefinitionArn)"
SUBNETS="$(output TrainingSubnetIds)"
SG="$(output TrainingSecurityGroupId)"
LOG_GROUP="$(output TrainingLogGroupName)"
BUCKET="$(output BucketName)"

# Los overrides se arman con python: concatenar JSON a mano con printf se rompe
# con cualquier URI que traiga caracteres especiales.
OVERRIDES="$(python3 - "$DATA_URI" ${CONFIGS[@]+"${CONFIGS[@]}"} <<'PY'
import json
import sys

data_uri, *extra_configs = sys.argv[1:]

environment = []
if data_uri:
    environment.append({"name": "PENGUINS_DATA_URI", "value": data_uri})

override = {"name": "train", "environment": environment}

# Con capas extra hay que repetir el command entero: ECS reemplaza la lista.
if extra_configs:
    override["command"] = [
        "--config", "configs/base.toml",
        "--config", "configs/cloud.toml",
    ]
    for path in extra_configs:
        override["command"].extend(["--config", path])

print(json.dumps({"containerOverrides": [override]}))
PY
)"

# Sin NAT: subred publica + IP publica. Sin ingress: solo sale a ECR, S3 y logs.
echo "==> run-task"
TASK_ARN="$(aws_ ecs run-task \
    --cluster "$CLUSTER" \
    --task-definition "$TASKDEF" \
    --launch-type FARGATE \
    --count 1 \
    --propagate-tags TASK_DEFINITION \
    --network-configuration "awsvpcConfiguration={subnets=[${SUBNETS}],securityGroups=[${SG}],assignPublicIp=ENABLED}" \
    --overrides "$OVERRIDES" \
    --query 'tasks[0].taskArn' --output text)"

if [[ -z "$TASK_ARN" || "$TASK_ARN" == "None" ]]; then
    echo "ERROR: ECS no devolvio un taskArn (revisa la cuota de Fargate y el SG)." >&2
    exit 1
fi
echo "==> task ${TASK_ARN##*/}"

echo "==> esperando el resultado (la primera corrida paga el pull de la imagen)"
aws_ ecs wait tasks-stopped --cluster "$CLUSTER" --tasks "$TASK_ARN"

EXIT_CODE="$(aws_ ecs describe-tasks --cluster "$CLUSTER" --tasks "$TASK_ARN" \
    --query 'tasks[0].containers[0].exitCode' --output text)"
STOPPED_REASON="$(aws_ ecs describe-tasks --cluster "$CLUSTER" --tasks "$TASK_ARN" \
    --query 'tasks[0].stoppedReason' --output text)"

echo
echo "==> log (${LOG_GROUP})"
aws_ logs tail "$LOG_GROUP" --since 30m --format short || true
echo "==> ultimo artefacto en s3://${BUCKET}/models/"
aws_ s3 ls "s3://${BUCKET}/models/" | tail -n 1 || true

if [[ "$EXIT_CODE" != "0" ]]; then
    echo "ERROR: la task termino con exit ${EXIT_CODE}. Razon: ${STOPPED_REASON}" >&2
    [[ "$EXIT_CODE" =~ ^[0-9]+$ ]] && exit "$EXIT_CODE"
    exit 1
fi

echo "OK: entrenamiento terminado"