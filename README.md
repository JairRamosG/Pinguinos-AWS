# Pinguinos AWS

Pipeline de clasificación de pingüinos sobre AWS, construido issue por issue como material de
aprendizaje. El detalle vive en `docs/`; este archivo es el punto de entrada.

## Qué hay

| Pieza | Entrada |
|---|---|
| Infraestructura (CDK, dos stacks) | `pinguinos/` · entrenamiento y serving |
| Entrenamiento como job efímero (ECS Fargate) | `./scripts/local/run-training.sh` |
| Servicio de inferencia (Streamlit en Fargate) | `./scripts/local/deploy-serve.sh` |
| IP actual del servicio | `./scripts/local/serve-ip.sh` |
| Jupyter y MLflow en la EC2 de desarrollo | `./scripts/remoto/instance-deploy.sh` |

## Acceder al servicio de inferencia

```bash
# 1. desplegar: resuelve la última run y tu IP pública
./scripts/local/deploy-serve.sh

# 2. obtener la IP actual (cambia cada vez que ECS reemplaza la tarea)
./scripts/local/serve-ip.sh
```

Abrí `http://<ip>:8501`. El security group solo acepta `8501` desde tu IP: si cambiás de red,
volvé a desplegar para actualizar el CIDR.

### Encendido y apagado

El servicio se apaga a las **17:00** y se enciende a las **09:00** (hora CDMX) con EventBridge
Scheduler. Fuera de horario no hay tarea ni IPv4 público: el costo de cómputo es cero, pero el
cluster, el security group y el log group siguen existiendo.

```bash
# encender a mano
aws ecs update-service --cluster pinguinos-serve --service pinguinos-serve --desired-count 1

# apagar a mano
aws ecs update-service --cluster pinguinos-serve --service pinguinos-serve --desired-count 0
```

Al volver a 1 la tarea es nueva y la IP cambia: usá `serve-ip.sh`.

## Pipeline

Los tests corren en cada PR. Al mergear a `main`, GitHub publica en ECR las imágenes cuyo código
cambió (`images-train.yml` e `images-serve.yml`, cada uno con sus `paths`) y comenta el `cdk diff`
del PR. El deploy a ECS **no** es automático: el artefacto queda listo y vos decidís cuándo
aplicarlo.

Configuración única del repositorio:

```bash
gh variable set AWS_ACCOUNT_ID      --body 792440910424
gh variable set AWS_PLAN_ROLE_ARN   --body arn:aws:iam::792440910424:role/github-ci-plan
gh variable set AWS_TRAIN_ROLE_ARN  --body arn:aws:iam::792440910424:role/github-ci-train
gh variable set AWS_SERVE_ROLE_ARN  --body arn:aws:iam::792440910424:role/github-ci-serve
gh variable set ALLOWED_IP          --body "$(curl -fsS https://checkip.amazonaws.com)/32"
gh variable set ALARM_EMAIL         --body "tu-correo@ejemplo.com"
```

Después de mergear, desplegá el artefacto que publicó CI:

```bash
git switch main && git pull --ff-only
./scripts/local/deploy-serve.sh --tag "$(git rev-parse --short HEAD)"
```

## Tests

```bash
uv run pytest
```

## Credenciales

Este proyecto usa roles de IAM. EC2 usa instance profiles y ECS usa task roles; nunca se commitean
credenciales.

- Sin access keys en el repositorio.
- MFA activo en el usuario IAM y en la cuenta root.
- Credenciales de corta duración vía SSO para los scripts locales.

## Documentación

| Documento | Rol |
|---|---|
| `docs/architecture.md` | el qué y el porqué |
| `docs/how-it-works.md` | modelo mental y repaso |
| `docs/implementation-plan.md` | orden de las fases |
