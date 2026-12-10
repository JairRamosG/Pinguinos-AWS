#!/usr/bin/env bash
set -euo pipefail

# Despliega el servicio de inferencia y muestra como llegarle.
#   ./scripts/local/deploy-serve.sh
#   ./scripts/local/deploy-serve.sh --run 2026-12-09T00-12-20Z
#   ./scripts/local/deploy-serve.sh --ip 203.0.113.7 --tag 4f2a9c1

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
STACK="PinguinosServeStack"
TRAINING_STACK="PinguinosStack"
CLUSTER="pinguinos-serve"
SERVICE="pinguinos-serve"

TAG="$(git -C "$ROOT" rev-parse --short HEAD)"
RUN=""
IP=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --tag) TAG="${2:?falta el valor de --tag}"; shift 2 ;;
        --run) RUN="${2:?falta el valor de --run}"; shift 2 ;;
        --ip)  IP="${2:?falta el valor de --ip}"; shift 2 ;;
        *)     echo "ERROR: argumento desconocido: $1" >&2; exit 2 ;;
    esac
done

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

# Tu IP publica, salvo que la pases a mano; se normaliza a /32.
if [[ -z "$IP" ]]; then
    IP="$(curl -fsS https://checkip.amazonaws.com | tr -d '[:space:]')"
fi
if [[ "$IP" != */* ]]; then
    IP="${IP}/32"
fi

BUCKET="$(aws_ cloudformation describe-stacks --stack-name "$TRAINING_STACK" \
    --query "Stacks[0].Outputs[?OutputKey=='BucketName'].OutputValue" --output text)"
if [[ -z "$BUCKET" || "$BUCKET" == "None" ]]; then
    echo "ERROR: el stack ${TRAINING_STACK} no esta desplegado (falta el bucket)." >&2
    exit 1
fi

# La run mas reciente: los timestamps ordenan lexicograficamente.
if [[ -z "$RUN" ]]; then
    RUN="$(aws_ s3 ls "s3://${BUCKET}/models/" | awk '{print $2}' | grep '/' | sort | tail -n 1 | tr -d '/')"
fi
if [[ -z "$RUN" ]]; then
    echo "ERROR: no hay artefactos en s3://${BUCKET}/models/. Corre el job primero." >&2
    exit 1
fi

if ! aws_ ecr describe-images --repository-name pinguinos/serve \
        --image-ids imageTag="$TAG" >/dev/null 2>&1; then
    echo "ERROR: no existe pinguinos/serve:${TAG} en ECR." >&2
    echo "Publica la imagen: ./scripts/local/build-and-push.sh serve" >&2
    exit 1
fi

echo "==> run:     ${RUN}"
echo "==> imagen:  serve:${TAG}"
echo "==> tu IP:   ${IP}"

(cd "$ROOT" && uv run cdk deploy "$STACK" \
    -c image_tag="$TAG" -c model_run="$RUN" -c allowed_ip="$IP")

echo "==> esperando a que el servicio quede estable (paga el pull de ~1.2 GB)"
aws_ ecs wait services-stable --cluster "$CLUSTER" --services "$SERVICE"

# La IP publica no esta en describe-tasks: hay que ir al ENI.
TASK_ARN="$(aws_ ecs list-tasks --cluster "$CLUSTER" --service-name "$SERVICE" \
    --query 'taskArns[0]' --output text)"
ENI="$(aws_ ecs describe-tasks --cluster "$CLUSTER" --tasks "$TASK_ARN" \
    --query "tasks[0].attachments[0].details[?name=='networkInterfaceId'].value" --output text)"
PUBLIC_IP="$(aws_ ec2 describe-network-interfaces --network-interface-ids "$ENI" \
    --query 'NetworkInterfaces[0].Association.PublicIp' --output text)"

echo "==> URL: http://${PUBLIC_IP}:8501"
echo -n "==> health: "
curl -fsS "http://${PUBLIC_IP}:8501/_stcore/health" && echo