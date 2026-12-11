#!/usr/bin/env bash
set -euo pipefail

# Imprime la IP publica actual de la tarea del servicio de inferencia.
# Con el servicio en 0 (scale-to-zero) no hay tarea: sale con error explicado.
#   ./scripts/local/serve-ip.sh

AWS_ARGS=()
if [[ -n "${AWS_PROFILE:-}" ]]; then
    AWS_ARGS=(--profile "$AWS_PROFILE")
fi

REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-$(aws "${AWS_ARGS[@]}" configure get region 2>/dev/null || true)}}"
if [[ -z "$REGION" ]]; then
    echo "ERROR: no se pudo resolver la region de AWS." >&2
    exit 1
fi

CLUSTER="${PENGUINS_SERVE_CLUSTER:-pinguinos-serve}"
SERVICE="${PENGUINS_SERVE_SERVICE:-pinguinos-serve}"

TASK_ARN="$(aws "${AWS_ARGS[@]}" --region "$REGION" ecs list-tasks \
    --cluster "$CLUSTER" --service-name "$SERVICE" --desired-status RUNNING \
    --query 'taskArns[0]' --output text)"

if [[ -z "$TASK_ARN" || "$TASK_ARN" == "None" ]]; then
    echo "ERROR: ${SERVICE} no tiene tareas corriendo (desired-count 0)." >&2
    echo "Encendelo: aws ecs update-service --cluster ${CLUSTER} --service ${SERVICE} --desired-count 1" >&2
    exit 1
fi

ENI="$(aws "${AWS_ARGS[@]}" --region "$REGION" ecs describe-tasks \
    --cluster "$CLUSTER" --tasks "$TASK_ARN" \
    --query "tasks[0].attachments[0].details[?name=='networkInterfaceId'].value" \
    --output text)"

aws "${AWS_ARGS[@]}" --region "$REGION" ec2 describe-network-interfaces \
    --network-interface-ids "$ENI" \
    --query 'NetworkInterfaces[0].Association.PublicIp' --output text