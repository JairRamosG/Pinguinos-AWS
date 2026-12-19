# Pinguinos AWS

[![Tests](https://github.com/JairRamosG/Pinguinos-AWS/actions/workflows/ci.yml/badge.svg)](https://github.com/JairRamosG/Pinguinos-AWS/actions/workflows/ci.yml)
[![Image train](https://github.com/JairRamosG/Pinguinos-AWS/actions/workflows/images-train.yml/badge.svg)](https://github.com/JairRamosG/Pinguinos-AWS/actions/workflows/images-train.yml)
[![Image serve](https://github.com/JairRamosG/Pinguinos-AWS/actions/workflows/images-serve.yml/badge.svg)](https://github.com/JairRamosG/Pinguinos-AWS/actions/workflows/images-serve.yml)
![Python](https://img.shields.io/badge/Python-3.11+-3776AB?style=for-the-badge&logo=python&logoColor=white)
![scikit-learn](https://img.shields.io/badge/scikit--learn-1.9+-F7931E?style=for-the-badge&logo=scikitlearn&logoColor=white)
![pandas](https://img.shields.io/badge/pandas-3.1+-150458?style=for-the-badge&logo=pandas&logoColor=white)
![Pydantic](https://img.shields.io/badge/Pydantic-2.14+-E92063?style=for-the-badge&logo=pydantic&logoColor=white)
![Streamlit](https://img.shields.io/badge/Streamlit-1.67+-FF4B4B?style=for-the-badge&logo=streamlit&logoColor=white)
![MLflow](https://img.shields.io/badge/MLflow-3.18+-0194E2?style=for-the-badge&logo=mlflow&logoColor=white)
![boto3](https://img.shields.io/badge/boto3-1.43+-FF9900?style=for-the-badge&logo=amazonwebservices&logoColor=white)

![AWS](https://img.shields.io/badge/AWS-FF9900?style=for-the-badge&logo=amazonwebservices&logoColor=white)
![AWS CDK](https://img.shields.io/badge/AWS%20CDK-2.275+-FF9900?style=for-the-badge&logo=amazonwebservices&logoColor=white)
![Amazon S3](https://img.shields.io/badge/Amazon%20S3-569A31?style=for-the-badge&logo=amazons3&logoColor=white)
![Amazon ECS](https://img.shields.io/badge/Amazon%20ECS-FF9900?style=for-the-badge&logo=amazonecs&logoColor=white)
![Amazon EC2](https://img.shields.io/badge/Amazon%20EC2-FF9900?style=for-the-badge&logo=amazonec2&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-2496ED?style=for-the-badge&logo=docker&logoColor=white)
![pytest](https://img.shields.io/badge/pytest-8.4+-0A9EDC?style=for-the-badge&logo=pytest&logoColor=white)
![uv](https://img.shields.io/badge/uv-0.12-DE5FE9?style=for-the-badge&logo=uv&logoColor=white)
![JupyterLab](https://img.shields.io/badge/JupyterLab-4.6+-F37626?style=for-the-badge&logo=jupyter&logoColor=white)
![GitHub Actions](https://img.shields.io/badge/GitHub%20Actions-2088FF?style=for-the-badge&logo=githubactions&logoColor=white)

**Pinguinos AWS** Es una plantilla que hice para poder ejecutar los experimentos de mi tesis de mantenimiento predictivo, implementa el ciclo de vida completo de un modelo de clasificación sobre AWS. Usa el dataset Palmer Penguins como caso de estudio para evitar complejidad en los datos y enfocarme en la infraestructura: almacena los datos en S3, entrena un pipeline de `scikit-learn` en una tarea efímera de ECS Fargate, persiste el artefacto con su procedencia y lo sirve mediante una aplicación Streamlit en Fargate.

Es un proyecto de aprendizaje construido issue por issue. La arquitectura está documentada
en detalle en `docs/`; este archivo es el punto de entrada.

---

## Tabla de contenido

- [Arquitectura](#arquitectura)
- [Composición del proyecto](#composición-del-proyecto)
- [Cómo funciona](#cómo-funciona)
- [Inicio rápido](#inicio-rápido)
- [Scripts](#scripts)
- [Pipeline y CI/CD](#pipeline-y-cicd)
- [Pruebas](#pruebas)
- [Seguridad y credenciales](#seguridad-y-credenciales)
- [Documentación](#documentación)

---

## Arquitectura

```mermaid
flowchart LR
    subgraph LOCAL["Desarrollo local"]
        CODE["Código fuente<br/>src/ · configs/ · docker/"]
        OPS["Scripts de operación"]
    end

    subgraph CI["GitHub Actions · OIDC"]
        TEST["Pruebas · pytest"]
        PUB["Publicación de imágenes"]
    end

    subgraph AWS["AWS · us-east-1"]
        ECR[("ECR<br/>train · serve · jupyter · mlflow")]
        S3D[("S3 datos<br/>data/raw · data/processed")]
        S3M[("S3 modelos<br/>models/ · reports/")]
        JOB["ECS Fargate<br/>job de entrenamiento"]
        SRV["ECS Fargate<br/>servicio Streamlit :8501"]
        DEV["EC2 de desarrollo<br/>Jupyter · MLflow"]
        OBS["CloudWatch Logs<br/>SNS pinguinos-alarms"]
    end

    BROWSER["Navegador"]

    CODE --> TEST --> PUB
    PUB -->|"tag = SHA del commit"| ECR
    OPS -->|"despliega y lanza"| JOB
    OPS -->|"despliega"| SRV
    ECR -->|"imagen train"| JOB
    ECR -->|"imagen serve"| SRV
    ECR -->|"imágenes jupyter / mlflow"| DEV
    S3D -->|"dataset"| JOB
    JOB -->|"model.pkl + manifest.json + cv.json"| S3M
    S3M -->|"carga única al arrancar"| SRV
    JOB --> OBS
    SRV --> OBS
    DEV --> OBS
    BROWSER -->|":8501 · solo IP autorizada"| SRV
    OPS -.->|"túnel SSM"| DEV
```

Principios de diseño:

- **Entrenamiento e inferencia son ciclos de vida distintos.** El entrenamiento es una tarea
  efímera; la inferencia es un servicio que escala a cero fuera de horario.
- **El artefacto es el contrato.** Ambos lados se comunican a través de `model.pkl` +
  `manifest.json`, nunca mediante memoria o un sistema de archivos compartido.
- **Preprocesamiento compartido.** `src/penguins_ml` se instala en las imágenes de
  entrenamiento e inferencia, lo que evita el *train/serve skew*.
- **Todo es destruible.** Los recursos usan `RemovalPolicy.DESTROY` y retención de logs
  acotada.
- **Sin credenciales estáticas.** Se usan roles de IAM por workload y OIDC para GitHub
  Actions.

---

## Composición del proyecto

### Estructura de directorios

```text
Pinguinos/
├── app.py                      # Punto de entrada de CDK: instancia los tres stacks
├── pinguinos/                  # Infraestructura como código (AWS CDK)
│   ├── pinguinos_stack.py      # S3, ECR, EC2 de desarrollo, IAM y alarmas
│   ├── serve_stack.py          # Servicio Fargate de inferencia, SG y scheduler
│   └── ci_stack.py             # Roles OIDC para GitHub Actions
├── src/penguins_ml/            # Paquete Python compartido
│   ├── config.py               # Configuración TOML validada con Pydantic
│   ├── data.py                 # Carga y validación de esquema
│   ├── transforms.py           # Pipeline de preprocesamiento
│   ├── train.py                # CLI de entrenamiento
│   ├── provenance.py           # Hashes, metadatos de git y manifest
│   ├── tracking.py             # Integración opcional con MLflow
│   ├── storage.py              # Acceso a almacenamiento local y S3
│   ├── serving.py              # Lógica de carga y predicción
│   └── serve.py                # Interfaz Streamlit
├── configs/                    # Configuración: base, local, cloud, mlflow y experimentos
├── Dockerfile.base             # Imagen base: Python + uv + dependencias + paquete
├── docker/                     # Dockerfiles derivados: train, serve, jupyter, mlflow
├── scripts/
│   ├── local/                  # Automatización desde la máquina local
│   └── remoto/                 # Scripts ejecutados en la EC2 vía SSM
├── notebooks/                  # Análisis exploratorio; no se despliega
├── tests/unit/                 # Pruebas unitarias y de infraestructura
├── docs/                       # Arquitectura, modelo mental, diagramas y plan
├── docker-compose.yml          # Jupyter y servicio de inferencia local
└── .github/workflows/          # CI/CD
```

### Componentes

| Componente | Implementación | Responsabilidad |
|---|---|---|
| **Datos** | S3 privado, versionado y cifrado | `data/raw/penguins.csv` y datos derivados |
| **Entrenamiento** | `penguins_ml.train` + ECS Fargate | Validación cruzada, métricas y escritura atómica del artefacto |
| **Artefacto** | S3 `models/<run_id>/` | `model.pkl`, `manifest.json` y `cv.json` con procedencia completa |
| **Inferencia** | `penguins_ml.serve` + Streamlit en Fargate | Carga el artefacto una vez y expone predicciones en `:8501` |
| **Desarrollo** | EC2 `t3.micro` con Jupyter y MLflow en contenedores | Análisis exploratorio y registro de experimentos vía túnel SSM |
| **Registro de imágenes** | ECR (`train`, `serve`, `jupyter`, `mlflow`) | Imágenes etiquetadas con el SHA del commit y escaneo al publicar |
| **Observabilidad** | CloudWatch Logs, alarmas y SNS | Retención de 14 días; alarmas de CPU, memoria, errores y job fallido |
| **CI/CD** | GitHub Actions con OIDC | Pruebas en PR y publicación de imágenes al integrar en `main` |
| **Infraestructura** | AWS CDK (Python) | Stacks `PinguinosStack`, `PinguinosServeStack` y `GithubOidcStack` |

---

## Cómo funciona

### Entrenamiento y artefacto

El punto de entrada es el CLI `python -m penguins_ml.train`, que se ejecuta en cuatro fases:

1. **Configuración:** carga las capas TOML indicadas con `--config` y aplica overrides.
2. **Datos:** lee el dataset desde una ruta local o `s3://` y valida el esquema.
3. **Entrenamiento:** ejecuta validación cruzada estratificada y entrena con todo el dataset.
4. **Artefacto:** escribe de forma atómica en `artifacts/<run_id>/` (o en S3).

```text
artifacts/<run_id>/
├── model.pkl        # Pipeline completo: preprocesamiento + estimador
├── manifest.json    # Procedencia: SHA de git, hash del dataset, versiones, config y métricas
└── cv.json          # Métricas por fold
```

Códigos de salida: `0` artefacto completo, `1` error de ejecución y `2` error de
configuración.

En AWS, el mismo comando se ejecuta como una tarea efímera de ECS Fargate mediante
`./scripts/local/run-training.sh`, que verifica la imagen en ECR, despliega el stack y espera
el resultado. El job no interactúa con MLflow: su procedencia queda en `manifest.json`.

### Inferencia

`penguins_ml.serving` concentra la lógica de carga y predicción, y `penguins_ml.serve` expone
la interfaz Streamlit. El modelo se carga una sola vez por proceso y la UI muestra el
`run_id`, `config_hash` y las métricas del artefacto activo.

La precedencia para resolver el artefacto es: `--model-uri` > variable de entorno
`PENGUINS_MODEL_URI` > último artefacto local de `artifacts/`. Se admiten rutas locales y
`s3://`.

En AWS, `PinguinosServeStack` despliega una tarea Fargate con IP pública y un security group
que solo permite el puerto `8501` desde la IP del operador (`/32`). El health check es
`/_stcore/health`. Como la IP cambia cuando ECS reemplaza la tarea, `serve-ip.sh` la resuelve
en cada despliegue.

**Encendido y apagado programado:** EventBridge Scheduler enciende el servicio a las 09:00 y
lo apaga a las 17:00 (hora de Ciudad de México). Fuera de horario el servicio queda en
`desired-count 0`: no hay tarea ni IPv4 público, aunque el clúster, el security group y el
log group permanecen. Al volver a 1, la IP cambia.

```bash
# Encender y apagar manualmente
aws ecs update-service --cluster pinguinos-serve --service pinguinos-serve --desired-count 1
aws ecs update-service --cluster pinguinos-serve --service pinguinos-serve --desired-count 0
```

### Desarrollo y experimentación

La EC2 de desarrollo ejecuta JupyterLab y MLflow en contenedores sobre una instancia
`t3.micro`. Ninguno expone puertos públicos: ambos escuchan en `127.0.0.1` y se accede por
túneles de SSM Session Manager.

```bash
./scripts/local/ssm-tunnel.sh jupyter   # http://localhost:8888
./scripts/local/ssm-tunnel.sh mlflow    # http://localhost:5000
```

Los notebooks son para explorar. Cualquier transformación que pase a producción se reescribe
en `src/penguins_ml/` y se cubre con pruebas.

---

## Inicio rápido

### Requisitos

- Python 3.11+
- [uv](https://docs.astral.sh/uv/)
- Docker
- AWS CLI v2 con sesión SSO activa
- AWS CDK (se invoca con `uv run cdk`)

### 1. Preparar el entorno y ejecutar las pruebas

```bash
uv sync --extra dev --extra infra
uv run pytest
```

### 2. Entrenar localmente

```bash
uv run python -m penguins_ml.train \
  --config configs/base.toml \
  --config configs/local.toml
```

El artefacto queda en `artifacts/<run_id>/`.

### 3. Servir localmente

```bash
./scripts/local/build-images.sh
docker compose up serve   # http://localhost:8501
```

### 4. Desplegar en AWS

```bash
# Publicar las imágenes con el SHA del commit actual
./scripts/local/build-and-push.sh

# Lanzar el entrenamiento como tarea Fargate
./scripts/local/run-training.sh

# Desplegar el servicio de inferencia
./scripts/local/deploy-serve.sh

# Obtener la IP pública actual del servicio
./scripts/local/serve-ip.sh
```

Abre `http://<ip>:8501`. El security group solo acepta el puerto `8501` desde la IP del
operador: si cambias de red, vuelve a ejecutar `deploy-serve.sh` para actualizar el CIDR.

`deploy-serve.sh` acepta `--tag <sha>`, `--run <run_id>` y `--ip <ip>`.

Para desplegar el artefacto publicado por CI después de integrar en `main`:

```bash
git switch main && git pull --ff-only
./scripts/local/deploy-serve.sh --tag "$(git rev-parse --short HEAD)"
```

---

## Scripts

| Script | Descripción |
|---|---|
| `scripts/local/build-images.sh` | Construye la imagen base y las imágenes derivadas (tag `local` por defecto) |
| `scripts/local/build-and-push.sh` | Construye y publica imágenes en ECR con el SHA corto del commit |
| `scripts/local/migrar-s3.sh` | Sube los datos al bucket S3 del stack |
| `scripts/local/run-training.sh` | Lanza y monitorea el job de entrenamiento en Fargate |
| `scripts/local/deploy-serve.sh` | Despliega el servicio de inferencia (`--tag`, `--run`, `--ip`) |
| `scripts/local/serve-ip.sh` | Imprime la IP pública actual de la tarea de inferencia |
| `scripts/local/ssm-tunnel.sh` | Abre un túnel SSM a Jupyter (`8888`) o MLflow (`5000`) |
| `scripts/local/remote-run.sh` | Ejecuta un script remoto en la EC2 a través de SSM |
| `scripts/remoto/instance-bootstrap.sh` | Prepara la EC2: Docker, swap y directorios |
| `scripts/remoto/instance-deploy.sh` | Despliega los contenedores de Jupyter y MLflow en la EC2 |

---

## Pipeline y CI/CD

| Workflow | Disparador | Acción |
|---|---|---|
| `ci.yml` | Pull request y push a `main` | Ejecuta `uv run pytest` |
| `images-train.yml` | Push a `main` con cambios en `src/`, `configs/`, `Dockerfile.base`, dependencias o el Dockerfile de train | Construye y publica `pinguinos/train:<SHA>` en ECR |
| `images-serve.yml` | Push a `main` con cambios en los insumos compartidos o el Dockerfile de serve | Construye y publica `pinguinos/serve:<SHA>` en ECR |

- La autenticación con AWS usa **OIDC** y los roles `github-ci-train` y `github-ci-serve`,
  cada uno acotado a su repositorio de ECR y a la rama `main`.
- La publicación de imágenes es automática; el **despliegue a ECS es manual** y queda a
  decisión del operador.
- Las imágenes se etiquetan con el SHA corto del commit; nunca se usa `latest`.

Variables de repositorio necesarias en GitHub:

```bash
gh variable set AWS_TRAIN_ROLE_ARN --body arn:aws:iam::792440910424:role/github-ci-train
gh variable set AWS_SERVE_ROLE_ARN --body arn:aws:iam::792440910424:role/github-ci-serve
```

---

## Pruebas

```bash
uv run pytest
```

La suite cubre el paquete (`config`, `transforms`, `train`, `tracking`, `serving` y
`storage`) y la infraestructura definida en CDK. En CI se ejecuta en cada pull request.

---

## Seguridad y credenciales

- Sin access keys en el repositorio ni en las imágenes.
- EC2 usa instance profiles; ECS usa *execution roles* y *task roles* separados por mínimo
  privilegio.
- GitHub Actions se autentica con OIDC; no hay secretos estáticos de AWS.
- El bucket S3 es privado, versionado y cifrado.
- MFA activo en el usuario IAM y en la cuenta root.
- Las credenciales locales se obtienen con SSO y son de corta duración.

---

## Documentación

| Documento | Rol |
|---|---|
| `docs/architecture.md` | El qué y el porqué: componentes, decisiones y costos |
| `docs/how-it-works.md` | Modelo mental, operación y repaso |
| `docs/diagrams.md` | Diagramas de topología y flujos |
| `docs/implementation-plan.md` | Orden de las fases de implementación |
