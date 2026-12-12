# Cómo funciona este proyecto — apuntes vivos

> **Documento vivo.** Se actualiza al cerrar cada issue.
> Última actualización: 2026-11-27 · Fase actual: 4 (EC2 de desarrollo)

Este documento no reemplaza a `architecture.md` (el *qué*) ni a
`implementation-plan.md` (el *en qué orden*). Es el **modelo mental**: cómo encajan
las piezas y cómo se mueve un cambio desde tu editor hasta la nube.

---

## Cómo usar este documento

- Léelo antes de cada sesión de trabajo. Son 5 minutos y te devuelve el contexto.
- Al cerrar un issue, se actualizan: la tabla de estado (§11), el mapa acumulado (§12) y
  el registro de cambios (§13).
- Si algo de aquí contradice al código, **el código gana** y este documento se corrige.

---

## 1. La regla que ordena todo

**Tu código no corre en la nube. Lo que corre es una imagen.**

Esa frase resuelve el 80 % de la confusión inicial. Tu laptop tiene archivos `.py`; la nube
tiene contenedores ejecutándose. Entre ambos hay dos artefactos intermedios: el commit y la
imagen.

Corolario: **editar un archivo no cambia nada en la nube**. Hace falta un camino completo
hasta el despliegue.

---

## 2. Los cuatro artefactos

| Artefacto | Lo produce | Vive en | Contiene |
|---|---|---|---|
| **Código** | `git commit` | GitHub | La fuente de verdad |
| **Imagen** | `docker build` | ECR | Python + dependencias + tu paquete |
| **Modelo** | `python -m penguins_ml.train` | `artifacts/` → S3 | `model.pkl` + `manifest.json` + `cv.json` |
| **Template** | `cdk synth` | `cdk.out/` → CloudFormation | Qué recursos deben existir |

```mermaid
flowchart LR
    SRC["src/ + configs/<br/>(código fuente)"] -->|"git commit"| GIT[("GitHub")]
    SRC -->|"docker build"| IMG["imagen :SHA"]
    IMG -->|"docker push"| ECR[("ECR")]
    SRC -->|"python -m penguins_ml.train"| ART["artefacto de modelo<br/>model.pkl + manifest"]
    ART -->|"upload"| S3A[("S3 modelos")]
    CDK["pinguinos_stack.py"] -->|"cdk synth"| TPL["template JSON"]
    TPL -->|"cdk deploy"| CFN["CloudFormation"]
    CFN -->|"crea"| INFRA["recursos reales"]
    ECR -->|"pull"| INFRA
```

Ninguno reemplaza a otro:

- El código no corre en la nube. **La imagen corre.**
- La imagen no sabe dónde vive. **El template lo decide.**
- El template no contiene tu lógica. **Solo declara recursos.**
- El **modelo** no se construye: se **produce ejecutando** el entrenamiento. La imagen es
  el código; el artefacto es el resultado. Cambiar el modelo no exige reconstruir la imagen.

---

## 3. Cómo se acomoda el código

```text
pinguinos/
├── src/penguins_ml/          ← el paquete: se instala DENTRO de las imágenes
│   ├── config.py             ← lee y valida la config
│   ├── data.py               ← load_dataframe() (stub) + validate_schema()
│   ├── transforms.py         ← build_pipeline(): compartido por train y serve
│   ├── provenance.py         ← hashes, git, fingerprint y manifest
│   ├── train.py              ← ENTRYPOINT de la imagen train
│   ├── serving.py            ← carga del artefacto y predicción (sin Streamlit)
│   └── serve.py              ← ENTRYPOINT de la imagen serve: UI de Streamlit
├── configs/
│   ├── base.toml             ← qué entrenar
│   ├── local.toml            ← dónde, en tu laptop
│   └── cloud.toml            ← dónde, en AWS
├── Dockerfile.base           ← Python + uv + deps + el paquete
├── docker/
│   ├── train.Dockerfile      ← FROM base + ENTRYPOINT train
│   ├── serve.Dockerfile      ← FROM base + extra serve + Streamlit
│   └── jupyter.Dockerfile    ← FROM base + extras dev/jupyter + JupyterLab
├── scripts/
│   ├── local/                ← se ejecutan en tu máquina
│   │   ├── build-images.sh   ← construye base -> train/serve/jupyter/mlflow
│   │   ├── build-and-push.sh ← publica en ECR con credenciales temporales
│   │   ├── migrar-s3.sh      ← sube los datos al bucket
│   │   ├── ssm-tunnel.sh     ← port forwarding SSM (jupyter/mlflow)
│   │   └── remote-run.sh     ← ejecuta un script local en la EC2 por SSM
│   └── remoto/               ← se ejecutan DENTRO de la EC2
│       ├── instance-bootstrap.sh ← docker, swap, directorios, red
│       └── instance-deploy.sh    ← pull verificado y contenedores
├── docker-compose.yml        ← levanta Jupyter y serve en local
├── .dockerignore             ← qué NO entra al contexto de build
├── pinguinos/                ← CDK: describe la infraestructura
│   └── pinguinos_stack.py    ← bucket, ECR, EC2, IAM y auto-stop
├── notebooks/                ← NUNCA se despliega
└── tests/
```

**La pieza que hace que todo funcione:** `src/penguins_ml/` se instala en **las dos**
imágenes. Por eso el preprocesamiento no puede divergir entre entrenamiento e inferencia:
es literalmente el mismo código.

`train.py` y `serve.py` son dos puertas de entrada al mismo edificio. Uno entrena, el otro
predice, y ambos importan `transforms.py`.

---

## 4. El entrenamiento y su artefacto

El CLI `python -m penguins_ml.train` corre en **cuatro fases**, y cada una falla antes
de la siguiente:

```mermaid
flowchart LR
    C["1. config<br/>TOML + overrides"] --> V["2. datos<br/>read_csv + validate_schema"]
    V --> T["3. entrenamiento<br/>CV + fit final"]
    T --> A["4. artefacto<br/>escritura atómica"]
    C -.->|"exit 2"| X["falla"]
    V -.->|"exit 1"| X
    T -.->|"exit 1"| X
```

| Fase | Qué hace | Si falla |
|---|---|---|
| **1. Config** | `load_config(*paths)` + overrides de CLI | exit **2** (error de uso) |
| **2. Datos** | `read_csv` + `validate_schema` + `folds ≤ clase minoritaria` | exit **1** |
| **3. Entrenamiento** | `cross_validate` para métricas y después `fit` sobre todo el dataset | exit **1** |
| **4. Artefacto** | escritura atómica en `artifacts/<run_id>/` | exit **1** |

La salida es un **directorio**, no un archivo:

```text
artifacts/<run_id>/
├── model.pkl        ← Pipeline completo (preprocesador + estimador)
├── manifest.json    ← procedencia: de dónde salió
└── cv.json          ← métricas por fold
```

### Por qué tres archivos

| Archivo | Responde |
|---|---|
| `model.pkl` | "¿cómo predigo?" |
| `cv.json` | "¿cómo rindió en cada fold?" |
| `manifest.json` | "¿de dónde salió?" |

El manifest es el **contrato de procedencia**:

| Campo | Responde |
|---|---|
| `code.git_sha` / `git_dirty` | qué código lo produjo (y si había cambios sin commitear) |
| `data.etag` / `rows` / `bytes` | sobre qué bytes exactos se entrenó |
| `runtime` | con qué versiones de Python, sklearn y pandas |
| `config` + `config_hash` | con qué receta exacta |
| `config_sources` | qué capas de TOML se cargaron |
| `overrides` | qué se pisó por CLI |
| `cv` + `metrics` | cómo se evaluó |
| `tracking` | dónde quedó registrada la corrida (`uri`, `experiment`, `run_id`) |

El manifest es **schema v2**: `run_id` (raíz) identifica la carpeta del artefacto, y
`tracking.run_id` la corrida de MLflow. Son dos ids distintos y no se mezclan.

### La escritura es atómica

El artefacto se escribe primero en `artifacts/.tmp-<uuid>/` y recién al final se renombra
a `artifacts/<run_id>/`. Si el proceso muere a mitad, **no queda un artefacto parcial**:
un `.pkl` truncado que parece válido es peor que ninguno.

### Exit codes: el contrato con quien te lanza

| Código | Significado | Quién lo usa |
|---|---|---|
| `0` | Artefacto completo | ECS marca la task exitosa |
| `1` | Falla de ejecución | Reintentar o alertar |
| `2` | Error de config/uso | No reintentar: el input está mal |

En la nube nadie mira la pantalla: el **exit code** es la señal que usa ECS para decidir
si el entrenamiento fue exitoso.

### Corrida real

```bash
python -m penguins_ml.train \
  --config configs/base.toml \
  --config configs/local.toml
```

```text
INFO artefacto: artifacts/2026-11-06T19-43-15Z
INFO manifest: sha256:deb1b8cf...
INFO accuracy: 0.9913 +- 0.0116
INFO f1_macro: 0.9906 +- 0.0121
```

Que `accuracy` y `f1_macro` estén cerca no es casual: el dataset está moderadamente
balanceado. Si divergieran, `f1_macro` sería la señal de que una clase se está perdiendo.

### El entrenamiento como job (ECS Fargate)

Desde #13 el mismo CLI corre además como **tarea efímera** en Fargate: nace, entrena y muere. No
queda un servidor de entrenamiento encendido entre corridas.

```mermaid
flowchart LR
    OP["run-training.sh --tag SHA"] --> VER["verifica la imagen en ECR"]
    VER --> CDK["cdk deploy -c image_tag=SHA"]
    CDK --> RUN["ecs run-task · FARGATE"]
    RUN --> ECR["ECR pinguinos/train:SHA"]
    RUN --> RAW["S3 data/raw/penguins.csv"]
    RUN --> MOD["S3 models/RUN_ID/"]
    RUN --> CW["CloudWatch /ecs/pinguinos/train"]
    RUN --> EXIT["exit code 0 / 1 / 2"]
```

**Dos roles, no uno.** El *execution role* lo usa el agente de ECS **antes** de que arranque tu
proceso: baja la imagen del repo `train` y escribe logs. El *task role* lo usa tu código **ya
corriendo**: lee `data/raw/*` y escribe `models/*`. Ninguno tiene los permisos del otro, y los
tests de CDK lo verifican.

| | Execution role | Task role |
|---|---|---|
| Lo usa | el agente de ECS | tu proceso |
| ECR | `GetAuthorizationToken`, `BatchGetImage`, `GetDownloadUrlForLayer`, `BatchCheckLayerAvailability` sobre `train` | — |
| S3 | — | `GetObject` sobre `data/raw/*`, `PutObject` sobre `models/*` |
| Logs | `CreateLogStream`, `PutLogEvents` | — |

**El comando.** La imagen ya trae `configs/` (`Dockerfile.base` hace `COPY configs ./configs`), así
que el `command` solo elige capas:

```bash
python -m penguins_ml.train --config configs/base.toml --config configs/cloud.toml
```

Otra config no reconstruye la imagen: `--config configs/exp_max_depth8.toml` reemplaza el
`command` por `containerOverrides` y el `config_hash` cambia solo.

**Por qué no escribe en MLflow.** El servidor MLflow vive en la EC2 y escucha en `127.0.0.1:5000`.
Una tarea Fargate no lo alcanza: no hay ingress y el proceso ni siquiera está en la interfaz del
host. La procedencia del job queda en `manifest.json` (`config_hash`, `data.etag`, `code.git_sha`).

```bash
./scripts/local/run-training.sh              # tag = HEAD corto
./scripts/local/run-training.sh --tag 4f2a9c1
```

---

## 5. Cómo se construyen las imágenes

No hay un Dockerfile por imagen. Hay **una base y tres derivadas**:

```mermaid
flowchart LR
    BASE["penguins/base:local<br/>Python + uv + deps + paquete"] --> TRAIN["penguins/train:local<br/>ENTRYPOINT del CLI"]
    BASE --> SERVE["penguins/serve:local<br/>+ streamlit"]
    BASE --> JUPY["penguins/jupyter:local<br/>+ jupyterlab"]
```

### Los archivos

| Archivo | Qué define |
|---|---|
| `Dockerfile.base` | Python 3.11 + uv + dependencias + el paquete |
| `docker/train.Dockerfile` | `FROM base` + entrypoint `python -m penguins_ml.train` |
| `docker/serve.Dockerfile` | `FROM base` + extra `serve` + Streamlit |
| `docker/jupyter.Dockerfile` | `FROM base` + extras `dev`/`jupyter` + JupyterLab |
| `.dockerignore` | qué **no** entra al contexto de build |
| `scripts/local/build-images.sh` | construye las cuatro en orden |
| `scripts/local/build-and-push.sh` | construye con SHA y publica `train`/`serve`/`jupyter`/`mlflow` en ECR |
| `docker-compose.yml` | levanta Jupyter local |

### El orden es obligatorio

```bash
./scripts/local/build-images.sh          # base -> train / serve / jupyter
```

Las derivadas empiezan con `FROM penguins/base:local`. Si la base no existe, fallan con
`pull access denied`. Y si reconstruís la base, las derivadas **no** se actualizan solas:
son fotos, no referencias vivas.

### Publicar en ECR (`build-and-push.sh`)

`build-and-push.sh` es el camino de publicación. No reconstruye lógica: reutiliza
`build-images.sh` con el SHA corto y empuja las imágenes elegidas (las cuatro por defecto).

```bash
./scripts/local/build-and-push.sh
```

Usa `AWS_PROFILE` si está definido; si no, la cadena de credenciales por defecto de la CLI.

1. Exige el árbol de git limpio: el tag debe identificar exactamente un commit.
2. Resuelve la cuenta con `aws sts get-caller-identity` y arma el registro
   `<cuenta>.dkr.ecr.us-east-1.amazonaws.com`.
3. Obtiene un token con `aws ecr get-login-password` y hace `docker login`.
4. Construye `penguins/{train,serve,jupyter,mlflow}:<SHA>` con `build-images.sh`.
5. Etiqueta y empuja a `pinguinos/{train,serve,jupyter,mlflow}:<SHA>`.
6. Verifica que el label `org.opencontainers.image.revision` sea el SHA completo.

| Local | ECR |
|---|---|
| `penguins/train:<SHA>` | `pinguinos/train:<SHA>` |
| `penguins/serve:<SHA>` | `pinguinos/serve:<SHA>` |
| `penguins/jupyter:<SHA>` | `pinguinos/jupyter:<SHA>` |

#### Credenciales aisladas

El script crea un `DOCKER_CONFIG` temporal con `mktemp -d`, lo exporta y lo borra con
`trap ... EXIT`. `docker login` y `docker push` usan ese directorio, no
`~/.docker/config.json`. Por eso no depende de `credsStore: desktop`, de `pass` ni de
ningún credential helper local. El token de ECR queda en el directorio temporal (0700)
y desaparece al terminar; si Docker avisa que lo guarda sin cifrar, es esperado.

La infraestructura ECR vive en CDK: tres repositorios `pinguinos/train`,
`pinguinos/serve` y `pinguinos/jupyter`, con escaneo al push, lifecycle para imágenes
untagged a 14 días y `RemovalPolicy.DESTROY` + `empty_on_delete=True`. Los tests de CDK
cubren los tres repos, los nombres, el escaneo, el lifecycle y el borrado.

### Qué entra y qué no

| Entra a la imagen | No entra |
|---|---|
| `src/`, `configs/`, `pyproject.toml`, `uv.lock` | `data/`, `.git`, `.venv`, `artifacts/`, `notebooks/` |

Datos y secretos se **montan** en runtime, nunca se hornean. Un secreto en una capa queda
para siempre, aunque lo borres después: `docker history` lo muestra.

### Procedencia dentro del contenedor

El `.git` no entra a la imagen (lo excluye `.dockerignore`), así que `git rev-parse` no
funciona adentro. El SHA se inyecta en el build:

```bash
docker build --build-arg GIT_SHA="$(git rev-parse HEAD)" ...
```

```dockerfile
ARG GIT_SHA=unknown
ENV PENGUINS_GIT_SHA=${GIT_SHA}
```

Y `provenance.py` lee primero `PENGUINS_GIT_SHA`; si no existe, usa git. Por eso el manifest
generado dentro del contenedor tiene el SHA real y no `unknown`.

### Tamaños medidos

| Imagen | Tamaño |
|---|---|
| `base` | 829 MB |
| `train` | 829 MB |
| `serve` | 1.24 GB |
| `jupyter` | 1.25 GB |

La diferencia entre 1.38 GB y 829 MB fue un `chown -R` después de instalar: en overlayfs
duplica el `.venv` en una capa nueva. Se evita con `COPY --chown` y `USER` **antes** del
`uv sync`.

### Cómo se ejecuta

```bash
# entrenar (data y artifacts montados)
docker run --rm \
  -v "$PWD/data:/app/data:ro" \
  -v "$PWD/artifacts:/app/artifacts" \
  penguins/train:local --config configs/base.toml --config configs/local.toml

# servir
docker run -d --name serve -p 8501:8501 penguins/serve:local

# jupyter
docker compose up jupyter
```

### Las tres reglas

1. Corre como `appuser` (uid 1000), **no root**.
2. **No contiene datos ni credenciales.**
3. En ECR el tag es el SHA corto (`build-and-push.sh`); en desarrollo, `local`.

---

## 6. Cómo se sirve el modelo (inferencia)

El ciclo local se cierra con `serve.py`: carga el artefacto **una vez** y devuelve
predicciones.

```mermaid
flowchart LR
    A["artifacts/<run_id>/"] -->|"streamlit run"| S["serve.py<br/>(Streamlit)"]
    S -->|"predict_proba"| P["especie<br/>+ probabilidades"]
```

### De dónde sale el modelo

Precedencia, de mayor a menor:

1. `--model-uri` (argumento del script)
2. `PENGUINS_MODEL_URI` (variable de entorno, inyectada por compose)
3. el **último** artefacto de `artifacts/`

El artefacto se monta `:ro`: la inferencia lo lee, pero **no puede modificarlo**.

### Cómo se ejecuta

```bash
docker compose up serve          # http://localhost:8501
# o sin contenedor
uv run streamlit run src/penguins_ml/serve.py
```

### Servir desde S3

`PENGUINS_MODEL_URI` también acepta URIs `s3://`:

```bash
PENGUINS_MODEL_URI=s3://pinguinos-792440910424/models/ docker compose up serve
```

- Con barra final (`models/`), lista los prefijos y toma el run más reciente.
- Sin barra, o terminada en `model.pkl`, usa ese run exacto.
- El contenedor monta `~/.aws:ro`. Si el token SSO caduca, `aws sso login` en el host
  y reiniciar el contenedor.
- `serving._materialize_s3` descarga `model.pkl` y `manifest.json` a un directorio
  temporal; la lógica local de carga no cambia.

### Las tres reglas de inferencia

1. **Se carga una vez** (`@st.cache_resource`), no por cada petición.
2. **Nunca reentrena ni escribe** el artefacto.
3. **La UI muestra la versión** (`run_id`, `config_hash`, métricas) leída del
   `manifest.json`: el usuario siempre sabe qué modelo está hablando.

### Separación de lógica

`serve.py` tiene la UI; `serving.py` tiene la carga y la predicción, sin importar
Streamlit. Por eso los tests pueden probar la lógica sin levantar una sesión, y la
UI se prueba con `AppTest`, el harness oficial de Streamlit.

### El servicio en Fargate

Desde #14 el modelo también se sirve como **servicio ECS**: una tarea que se mantiene encendida,
se reemplaza cuando cambia la imagen y se reinicia si cae. Es el otro extremo del ciclo: el job
(#13) nace y muere; el servicio se queda.

```mermaid
flowchart LR
    OP["deploy-serve.sh<br/>IP + run + tag"] --> ECR["ECR serve:SHA"]
    OP --> CDK["cdk deploy<br/>PinguinosServeStack"]
    CDK --> SVC["ECS service<br/>1 tarea · IP pública"]
    SVC --> S3["S3 models/RUN_ID/"]
    YOU["tu IP"] -->|"8501"| SVC
    OTRA["otra IP"] -.->|"bloqueado"| SVC
```

Tres cosas que cambian respecto de #13:

- **Ciclo de vida.** Un servicio tiene desired count; si la tarea muere, ECS la reemplaza. La IP
  pública es de la tarea, así que **cambia** en cada reemplazo: no es una URL estable.
- **Frontera.** Sin balanceador, el **security group** es la única frontera: una regla `8501`
  desde tu `/32`. Si falta la IP, el SG queda cerrado y nadie entra.
- **Rol.** El código de inferencia solo **lee**: `s3:GetObject` sobre `models/*`. Sin escritura
  y sin `ListBucket`, porque la run va pineada en vez de elegir "la más reciente" listando.

| | Execution role | Task role |
|---|---|---|
| Lo usa | el agente de ECS | tu proceso |
| ECR | pull de `pinguinos/serve` | — |
| S3 | — | `GetObject` sobre `models/*` |
| Logs | `CreateLogStream`, `PutLogEvents` | — |

**Cómo llega el modelo.** `PENGUINS_MODEL_URI` apunta a una run exacta
(`s3://…/models/<run_id>`, **sin barra final**). La carga ocurre una vez por proceso, en el primer
render; el log `modelo <run> cargado` es la prueba de que está sirviendo ese artefacto.

**Salud.** `/_stcore/health` valida el servidor de Streamlit, no el modelo: si la UI muestra error
pero el health responde `ok`, el problema es la run, no la red.

### Apagarlo sin destruirlo

Fuera de horario el servicio baja a `desired-count` 0 con EventBridge Scheduler: no hay tarea, no
hay IPv4 público y el costo de cómputo es cero. La infraestructura —cluster, SG, log group, roles,
task definition— sigue existiendo.

| Schedule | Cron (UTC) | CDMX | Acción |
|---|---|---|---|
| `pinguinos-serve-on` | `cron(0 15 * * ? *)` | 09:00 | `desiredCount=1` |
| `pinguinos-serve-off` | `cron(0 23 * * ? *)` | 17:00 | `desiredCount=0` |

Tres consecuencias que conviene tener presentes:

- **La IP cambia al volver a 1.** La tarea es nueva y el ENI también. `./scripts/local/serve-ip.sh`
  es la fuente: no guardes la IP en un marcador.
- **Con 0 el script falla a propósito**, explicando cómo encender; no imprime `None`.
- **Un `cdk deploy` devuelve `desired_count` a 1**, porque el template declara 1. Un deploy de
  tarde enciende el servicio hasta el apagado siguiente.

Encendido manual:
`aws ecs update-service --cluster pinguinos-serve --service pinguinos-serve --desired-count 1`.

---

## 7. Los tres viajes de un cambio

Saber **cuál** de estos tres flujos estás haciendo es la habilidad operativa central.

### A) Cambias lógica de la aplicación

```mermaid
flowchart LR
    E["editas src/"] --> T["pytest"] --> B["docker build :SHA"]
    B --> P["docker push a ECR"] --> D["cdk deploy<br/>(nuevo tag)"]
    D --> R["la tarea descarga :SHA"]
```

### B) Cambias infraestructura

```mermaid
flowchart LR
    E["editas pinguinos_stack.py"] --> S["cdk synth"] --> DF["cdk diff"] --> D["cdk deploy"]
```

### C) Cambias un notebook

```mermaid
flowchart LR
    E["editas el notebook"] --> G["git push"] --> N["nada se despliega"]
```

El flujo C es el que más se confunde. **Un notebook no requiere deploy.** Es exploración,
no producción.

---

## 8. Cómo manipulas la infraestructura

**No con clics. Con Python.**

```python
# pinguinos/pinguinos_stack.py
bucket = s3.Bucket(
    self, "DataBucket",
    versioned=True,
    removal_policy=RemovalPolicy.DESTROY,
    auto_delete_objects=True,
)
```

Ese archivo **es** el panel de control. Cambias el archivo y CDK calcula la diferencia entre
lo que declaras y lo que existe.

| Comando | Qué hace | Toca AWS |
|---|---|---|
| `cdk synth` | Convierte tu Python en template | No |
| `cdk diff` | Compara template vs realidad | Solo lee |
| `cdk deploy` | Aplica la diferencia | **Sí** |
| `cdk destroy` | Elimina el stack | **Sí** |
| `cdk bootstrap` | Prepara la cuenta y la región (una vez) | **Sí** |

Ciclo diario de infraestructura: `editar → synth → diff → deploy`. El `diff` es tu revisión
antes de tocar la cuenta.

### La máquina de desarrollo

Desde el issue #10 el stack también declara **una** EC2. No es un servidor de producción: es
el lugar donde ya vive Jupyter (#11) y donde después vivirá MLflow (#12).

| Pieza | Decisión | Por qué |
|---|---|---|
| Tipo | `t3.micro` (2 vCPU burstable, 1 GiB) | El dataset no pide cómputo; el límite real es RAM. `t3.nano` no alcanza para Jupyter |
| Disco | EBS `gp3` 30 GB cifrado, `delete_on_termination` | Sobrevive al `stop`; se va con la instancia en el `terminate` |
| Red | Subred pública + IP pública, **sin reglas de entrada** | Necesita salida (ECR, S3, SSM), no necesita recibir nada |
| Identidad | Instance profile con `AmazonSSMManagedInstanceCore` + S3 por prefijo | Ni access keys ni SSH: el rol lo entrega el instance profile |
| Metadata | IMDSv2 obligatorio (`http_tokens=REQUIRED`, hop limit 2) | Con hop limit 1 el contenedor no llega al metadata: cruza el bridge de Docker y boto3 se queda sin credenciales |
| Acceso | SSM Session Manager · port forwarding para Jupyter | La conexión la abre el agente **desde dentro**; no hay puerto escuchando en la IP pública |
| Apagado | Asociación `AWS-StopEC2Instance`, cron `0 5 * * ? *` | 05:00 UTC = 00:00 en Bogotá; `apply_only_at_cron_interval` evita corridas extra |

La VPC se **inyecta**: el stack recibe `vpc` opcional y, si no llega, resuelve la default con
`Vpc.from_lookup`. Eso es lo que permite testear sin credenciales ni red: los tests le pasan
una VPC de juguete.

Para entrar:

```bash
# el ID sale del output DevInstanceId de `cdk deploy`
aws ssm start-session --target i-xxxxxxxxxxxxxxxxx
```

### Jupyter vive en un contenedor, no en el host

La EC2 no tiene JupyterLab instalado. Corre la imagen que ya está en ECR:

```bash
docker run -d --name jupyter --restart unless-stopped \
  -p 127.0.0.1:8888:8888 \
  -v /srv/pinguinos/notebooks:/app/notebooks \
  -v /srv/pinguinos/data:/app/data \
  <cuenta>.dkr.ecr.us-east-1.amazonaws.com/pinguinos/jupyter:<SHA>
```

`-p 127.0.0.1:8888:8888` es la decisión que importa: el contenedor escucha en `8888`, pero el
host solo lo publica en loopback. Ni siquiera la IP pública de la instancia lo alcanza.

No hace falta que lo alcance: entrás por un túnel que viaja dentro de la sesión SSM.

```bash
aws ssm start-session --target <DevInstanceId> \
  --document-name AWS-StartPortForwardingSession \
  --parameters '{"portNumber":["8888"],"localPortNumber":["8888"]}'
# http://localhost:8888
```

No se abre ninguna regla de ingress. El tráfico va cifrado y autenticado por SSM, y no queda
un puerto olvidado en el security group.

#### De dónde sale la imagen

La instancia no tiene access keys: el instance profile firma el `get-login-password` y el
`pull`. El rol tiene los permisos mínimos, y solo sobre los repositorios que la instancia corre:

| Acción | Recurso |
|---|---|
| `ecr:GetAuthorizationToken` | `*` |
| `ecr:BatchCheckLayerAvailability` | repos `pinguinos/jupyter` y `pinguinos/mlflow` |
| `ecr:GetDownloadUrlForLayer` | repos `pinguinos/jupyter` y `pinguinos/mlflow` |
| `ecr:BatchGetImage` | repos `pinguinos/jupyter` y `pinguinos/mlflow` |

Ese alcance explica un error real: si el deploy intenta bajar `train` o `serve`, ECR responde
`AccessDenied`. La instancia solo descarga lo que ejecuta; el resto se publica pero no se baja.

`GetAuthorizationToken` no acepta ARN de repositorio: ese `*` es de la API, no un atajo. Por
eso el test de S3 filtra por acciones `s3:` en lugar de prohibir `*` en todo el rol.

El pull lo hace `scripts/remoto/instance-deploy.sh`: login, descarga y verificación del label
`org.opencontainers.image.revision` antes de reemplazar el contenedor. El tag es el commit, no `latest`.

#### El estado vive en el EBS

| Qué | Dónde | Sobrevive a `stop` | Sobrevive a `terminate` |
|---|---|---|---|
| Notebooks | `/srv/pinguinos/notebooks` (EBS) | Sí | No |
| Datos de trabajo | `/srv/pinguinos/data` (EBS) | Sí | No |
| Imagen | ECR | Sí | Sí |
| Código | GitHub | Sí | Sí |

**El EBS es copia de trabajo, no respaldo.** Si terminás la instancia, los notebooks se van con
ella. Y el notebook que escribís en la instancia no aparece solo en git: hay que traerlo.

#### Apagar la máquina no es matar Jupyter

`--restart unless-stopped` más `systemctl enable docker` hacen que, al arrancar la instancia,
Docker levante y devuelva el contenedor. El auto-stop de las 05:00 UTC se lo lleva junto con la
máquina, y al día siguiente vuelve solo.

El detalle está en el nombre: `unless-stopped` no revive el contenedor si **vos** lo detuviste a
mano. Es deliberado: distingue "se apagó la máquina" de "lo paré yo".

Con 1 GiB, Jupyter arranca pero el kernel de pandas queda al límite. Por eso el host tiene un
swapfile de 2 GB: no es rendimiento, es no despertarse con el OOM killer.

### MLflow vive en la misma EC2, en su propio contenedor

MLflow registra la **historia** de las corridas. No reemplaza a S3: el modelo que consume `serve`
sigue siendo `s3://.../models/<run_id>/`. MLflow guarda qué probaste, con qué config y cómo rindió.

Su default son **4 workers**. En esta instancia eso llevó el swap a 2/2 GB y los workers morían en
bucle. Con `--workers=1` entra sin drama.

| Qué | Dónde | `stop`/`start` | `terminate` |
|---|---|---|---|
| Corridas, parámetros, métricas | `/srv/pinguinos/mlflow/mlflow.db` | ✅ | ❌ |
| Copia de los artefactos | `/srv/pinguinos/mlflow/artifacts/` | ✅ | ❌ |
| Modelo desplegable | `s3://.../models/<run_id>/` | ✅ | ✅ |

#### La red es la conexión

Jupyter y MLflow están en la red Docker `pinguinos`. Jupyter lo alcanza como
`http://mlflow:5000` (nombre del contenedor); el host publica solo `127.0.0.1:5000` para el
túnel. No hay ingress ni puerto abierto al exterior.

La URI no está en el código: vive en `configs/mlflow.toml` (`[tracking] uri = ...`). Si el archivo
no se pasa con `--config`, el tracking queda apagado y `train` no registra nada.

#### Los flags que no son decorativos

| Flag | Por qué |
|---|---|
| `--workers=1` | con 4 workers, 1 GiB no alcanza: swap al tope y workers muriendo en bucle |
| `--allowed-hosts=...` | MLflow 3.18 rechaza Host desconocidos; incluye `localhost:5000` (navegador) y `mlflow:5000` (Jupyter) |
| `--artifacts-destination=...` | el servidor proxya las subidas; el cliente no necesita permisos de S3 |

`--backend-store-uri sqlite:////srv/pinguinos/mlflow/mlflow.db` es el cuarto: un archivo en el EBS,
sin base de datos que administrar.

Los configs se hornean en la imagen. Cambiar un TOML exige reconstruir y publicar; editar el
archivo en la instancia no cambia nada.

#### Correr una corrida

Dentro del contenedor de Jupyter (su venv, su red):

```bash
# el terminal de Jupyter abre sh: usá el Python del venv, no el del sistema
/app/.venv/bin/python -m penguins_ml.train \
  --config configs/base.toml --config configs/cloud.toml --config configs/mlflow.toml
```

La segunda corrida agrega `--config configs/exp_max_depth8.toml`. En la UI se comparan: mismo
`data.etag`, distinto `config_hash`, distinto `model.max_depth` y métricas por fold.

MLflow avisa que no encuentra Git. Es esperado: la imagen no trae el binario, y la procedencia
real viaja en el manifest (`code.git_sha`) desde el build.

#### Llegar a la UI

```bash
./scripts/local/ssm-tunnel.sh mlflow     # 127.0.0.1:5000 en tu laptop
```

El enlace que imprime la corrida usa `http://mlflow:5000`; en el navegador cambiá el host por
`localhost`.

### El auto-stop es una asociación, no un cron del sistema

No hay `cron` dentro de la instancia. Hay un recurso de SSM que, a las 05:00 UTC, ejecuta el
runbook `AWS-StopEC2Instance` con el ID de la instancia:

```text
Schedule de SSM (cron) → Association → Automation (AWS-StopEC2Instance) → ec2:StopInstances
```

Hay **dos roles distintos**, y confundirlos es el error clásico:

- **Rol de instancia** (`ec2.amazonaws.com`): deja que el *agente SSM de la instancia* hable con
  SSM y lea S3.
- **Rol de Automation** (`ssm.amazonaws.com`): deja que *SSM* ejecute `StopInstances`. Sin él la
  asociación existe, pero falla al ejecutar.

Y una restricción de la API que cuesta un deploy: `AutomationTargetParameterName` y `Targets`
van **juntos o no van**. Para runbooks de Automation el target se declara con
`Key=ParameterValues` (`InstanceIds` es de Run Command). El ID **no** va en `Parameters`: va en
`Targets`, y el nombre del parámetro del runbook que lo recibe va en
`AutomationTargetParameterName`.

### Cuánto cuesta tenerla apagada

Apagada no es gratis: el disco y la IP pública siguen existiendo.

| Concepto | Apagada | Encendida 8 h/día |
|---|---|---|
| Cómputo `t3.micro` | $0 | ~$2.50/mes |
| EBS `gp3` 30 GB | ~$2.40/mes | ~$2.40/mes |
| IPv4 pública | ~$3.65/mes | ~$3.65/mes |
| **Total** | **~$6.05/mes** | **~$8.55/mes** |

La lección: el auto-stop protege el cómputo, no el resto. A este tamaño, los costos fijos pesan
más que las horas de máquina. Jupyter no agrega un peso propio: es la misma instancia, ya
contada.

---

## 9. Cómo se siente vivo

"Vivo" no es una sensación. Son **señales verificables**:

| Señal | Cómo la ves |
|---|---|
| El servicio responde | `curl http://<ip>:8501/_stcore/health` → `ok` |
| Jupyter está arriba | por el túnel: `curl -s http://localhost:8888/api` devuelve la versión |
| Alguien usó el modelo | una línea en CloudWatch con `"event":"prediction"` |
| La versión correcta sirve | el log dice `modelo <ts> cargado` |
| El pipeline produjo algo nuevo | el manifest en S3 cambió de timestamp |
| Nada se cayó | la alarma está en `OK`, no en `ALARM` |

**El momento en que se siente vivo** no es cuando despliegas: es cuando **rompes algo, lo ves
en los logs, lo arreglas y se recupera**. Ahí entiendes que hay un sistema, no una demo.

---

## 10. Las seis preguntas del especialista

No es saber más servicios. Es poder responder estas seis **sin abrir la consola**:

1. ¿Dónde corre esto exactamente?
2. ¿Qué versión está corriendo ahora?
3. ¿Qué pasa si se cae?
4. ¿Cuánto cuesta este mes?
5. ¿Puedo destruirlo y recrearlo desde cero?
6. ¿Cómo sé que está sano?

Un junior responde 1 y 2 mirando la consola. Un especialista responde las seis con comandos,
y sabe **qué le falta** cuando alguna no tiene respuesta.

---

## 11. Estado del proyecto

Actualizado al: **2026-12-11**

| Issue | Estado | Qué existe ya |
|---|---|---|
| #1 Línea base | ✅ cerrado | `docs/` commiteado · MFA en usuario y root · budget $5/mes · `CDKToolkit` v32 |
| #2 Bucket S3 | ✅ construido y destruido | Bucket privado, versionado, cifrado, `DESTROY` + `auto_delete_objects` · 3 tests · ciclo completo verificado **con un objeto dentro** |
| #3 Paquete | ✅ cerrado | `penguins_ml` instalable · `pyproject.toml` con grupos `dev`/`infra` · `uv.lock` (40 paquetes) · config TOML validada con Pydantic · 8 tests |
| #4 Pipeline + EDA | ✅ cerrado | `ColumnTransformer` + `Pipeline` · `categorical` validada contra `features` · `validate_schema` · EDA con tabla de decisiones · 20 tests |
| #5 Entrenamiento | ✅ cerrado | CLI en 4 fases · CV estratificada + `f1_macro` · `model.pkl` + `manifest.json` + `cv.json` · escritura atómica · exit codes `0/1/2` · 30 tests |
| #6 Imágenes | ✅ cerrado | `Dockerfile.base` + `train`/`serve`/`jupyter` · script de build · compose para Jupyter · no-root · sin datos · procedencia inyectada · 34 tests · 829 MB / 1.24 GB / 1.25 GB |
| #7 Streamlit local | ✅ cerrado | `serving.py` (lógica) + `serve.py` (UI) · servicio `serve` en compose · montaje `:ro` · precedencia `--model-uri` > env > último · 46 tests |
| #8 S3 + sin keys | ✅ cerrado | `storage.py` (local/S3) · `load_dataframe` y fingerprint sobre `s3://` · `train` publica en S3 con `manifest.json` al final · `serve` descarga a temporal y toma el run más reciente · contenedor con `~/.aws:ro` · 13 tests con moto · run real en S3 · 59 tests |
| #9 ECR | ✅ construido | 4 repos `pinguinos/train`, `pinguinos/serve`, `pinguinos/jupyter`, `pinguinos/mlflow` (este último en #12) · scan on push · lifecycle untagged 14 días · `DESTROY` + `empty_on_delete` · tests de CDK · `build-and-push.sh` con tag SHA y credenciales temporales |
| #10 EC2 dev | ✅ construido y verificado | `t3.micro` AL2023 en subred pública, sin ingress · EBS `gp3` 30 GB cifrado · IMDSv2 · instance profile con SSM + S3 por prefijo · auto-stop 05:00 UTC con `AWS-StopEC2Instance` · VPC inyectable · 12 tests de CDK · el primer deploy falló en la asociación SSM y se corrigió con `ParameterValues`; el deploy real se hizo al construir #11 |
| #11 Jupyter | ✅ construido | Contenedor `pinguinos/jupyter:<SHA>` sobre la EC2 · `-p 127.0.0.1:8888` + túnel `AWS-StartPortForwardingSession` · bind mounts en `/srv/pinguinos` · `--restart unless-stopped` + Docker habilitado · swap 2 GB · hop limit 2 · permisos ECR acotados al repo · pull verificado por `scripts/remoto/instance-deploy.sh` · pull, túnel y notebook contra S3 verificados en la instancia · 22 tests de CDK |
| #12 MLflow | ✅ construido | Contenedor `pinguinos/mlflow:<SHA>` en la misma EC2 · SQLite y artefactos en `/srv/pinguinos/mlflow` · red `pinguinos` (Jupyter lo ve como `mlflow:5000`) · `127.0.0.1:5000` + túnel SSM · `--workers=1` y `--allowed-hosts` por la seguridad de MLflow 3.18 · repo ECR y pull acotado a jupyter+mlflow · `train` registra parámetros, métricas por fold y artefactos; manifest v2 con `tracking.run_id` · dos corridas comparadas (max_depth 5 vs 8) · deploy por `scripts/remoto/instance-deploy.sh` |
| #13 Training job | ✅ construido y verificado | Cluster ECS sin capacidad · SG propio sin reglas de entrada · log group `/ecs/pinguinos/train` con 14 días · dos roles disjuntos (execution: ECR + logs · task: S3 `data/raw/*` y `models/*`) · task definition Fargate 0.5 vCPU / 1 GB con la imagen `pinguinos/train:<SHA>` por contexto de CDK · `scripts/local/run-training.sh` verifica el tag en ECR, despliega, lanza y espera · 28 tests de CDK · **run real en Fargate**: task `2fd6a03683cb4d3e9bccd981584b2205`, artefacto `models/2026-12-09T00-12-20Z/`, accuracy 0.9913 ± 0.0116 y f1_macro 0.9906 ± 0.0121 |
| #14 Fargate serve | ✅ construido y verificado | Stack `PinguinosServeStack` separado: cluster propio, servicio Fargate de 1 tarea con IP pública, SG con un solo ingress `8501` desde el `/32` del operador (sin IP, el SG queda cerrado), log group `/ecs/pinguinos/serve` 14 días + `DESTROY`, execution role (ECR + logs) y task role (solo `GetObject` en `models/*`), `PENGUINS_MODEL_URI` pineada a una run sin barra final, circuit breaker con rollback · verificado: `/_stcore/health` respondió `ok` desde la IP del operador y no conectó desde otra red; el log nombró la run servida · 9 tests del stack |
| #15 Operación | ✅ construido | Schedules `pinguinos-serve-on` (09:00 CDMX) y `pinguinos-serve-off` (17:00 CDMX) con target universal `ecs:UpdateService` y rol acotado al servicio, sin Lambda · `scripts/local/serve-ip.sh` resuelve tarea → ENI → IP y falla explicando si no hay tarea · `deploy-serve.sh` lo reusa · README real · 14 tests del stack · ⬜ verificar en la cuenta: apagado/encendido por schedule y la IP nueva al volver a 1 |
| #16 Alarmas y costo | ✅ construido | Tópico SNS `pinguinos-alarms` con suscripción por email (`-c alarm_email` o `PENGUINS_ALARM_EMAIL`) · cuatro alarmas con `notBreaching`: CPU y memoria del servicio al 80% × 15 min, errores de predicción y job fallido · `MetricFilter` sobre `ERROR` (train) y `prediccion fallida` (serve) · `serve.py` loguea los errores de carga y predicción · retención de 14 días en los dos log groups · tags `project/env/owner` en los dos stacks · ⬜ verificar en la cuenta: alarmas fuera de INSUFFICIENT_DATA, suscripción confirmada y costo del mes |
| #17 CI/CD | ⬜ pendiente | — |
| #18 Drill | ⬜ pendiente | — |

**Dos estados distintos que conviene no confundir:**

- **Construido** = existe el código, los tests y la capacidad de desplegarlo.
- **Desplegado** = existe ahora mismo en la cuenta.

Este proyecto trabaja en modo construir-y-destruir: lo construido persiste en git, lo desplegado
es efímero.

**Lo que existe hoy en AWS** (además del bootstrap):

```mermaid
flowchart LR
    subgraph AWS["Cuenta AWS · us-east-1"]
        TK["CDKToolkit<br/>bucket de assets · 5 roles · SSM v32"]
        BUD["Budget Pinguinos-Mensual<br/>$5/mes · alerta 80%"]
    end
    EST["Al 2026-11-27: la EC2 dev corre Jupyter y MLflow<br/>(#11 y #12 verificados). El proyecto destruye al terminar:<br/>consultá la cuenta antes de asumir que sigue ahí"]
```

---

## 12. Mapa acumulado

Este diagrama crece con el proyecto. Cada cierre de issue agrega su bloque.

```mermaid
flowchart TB
    subgraph HOY["Construido"]
        BOOT["CDKToolkit<br/>(desplegado)"]
        S3["bucket S3 privado<br/>versionado · cifrado · destruible<br/>(verificado y destruido)"]
        PKG["penguins_ml<br/>paquete + config + pipeline"]
        TRN["CLI de entrenamiento<br/>local o S3 · model.pkl + manifest"]
        IMG["imágenes<br/>base · train · serve · jupyter"]
        UI["inferencia local o desde S3<br/>Streamlit + compose"]
        ECR["ECR<br/>pinguinos/train · serve · jupyter · mlflow<br/>scan + lifecycle 14d"]
        EC2["EC2 dev<br/>t3.micro · EBS 30 GB · SSM · auto-stop"]
        JUP["Jupyter sobre la EC2<br/>contenedor · loopback + túnel SSM<br/>EBS como copia de trabajo"]
        MLF["MLflow en la misma EC2<br/>SQLite + artefactos en EBS<br/>red pinguinos · 1 worker"]
        JOB["training job<br/>ECS Fargate · 2 roles · log 14d"]
        SRV["servicio de inferencia<br/>Fargate · :8501 · SG por IP"]
    end
    subgraph DESPUES["Lo que viene"]
        OBS["CloudWatch + alarmas"]
        CI["CI/CD OIDC"]
    end
    BOOT --> S3 --> PKG --> TRN --> IMG --> UI --> ECR --> EC2 --> JUP --> MLF --> JOB --> SRV --> OBS --> CI
```

---

## 13. Registro de cambios

| Fecha | Cambio |
|---|---|
| 2026-11-03 | Creación del documento. Issue #1 en curso: bootstrap completado, budget creado, MFA activo. |
| 2026-11-03 | Issue #1 cerrado. Issue #2 construido: bucket S3 privado, versionado, cifrado, con `DESTROY` + `auto_delete_objects`; 3 tests; ciclo deploy/destroy verificado con un objeto dentro. Se agrega la distinción construido ≠ desplegado. |
| 2026-11-03 | Issue #3 cerrado: paquete `penguins_ml`, `pyproject` con grupos, `uv.lock`, config TOML validada y 8 tests. El EDA se integra como **paso 0 del issue #4**, no como issue aparte, para no fragmentar el trabajo. |
| 2026-11-04 | Issue #4 cerrado: `ColumnTransformer` + `Pipeline`, `categorical` validada contra `features`, `validate_schema` y 20 tests. El EDA queda documentado en `notebooks/01_eda.ipynb`. |
| 2026-11-06 | Issue #5 cerrado: CLI de entrenamiento en 4 fases, CV estratificada con `accuracy` + `f1_macro`, manifest de procedencia, `cv.json`, escritura atómica y exit codes `0/1/2`. Verificado con 30 tests y una corrida real (0.9913 ± 0.0116). |
| 2026-11-07 | Issue #6 cerrado: `Dockerfile.base` + imágenes `train`/`serve`/`jupyter`, `.dockerignore`, script de build y compose para Jupyter. Corre como `appuser`, no contiene datos y la procedencia se inyecta por `--build-arg` (el `git_sha` ya no es `unknown`). Medido: 829 MB / 829 MB / 1.24 GB / 1.25 GB. Se agrega el capítulo §5. |
| 2026-11-10 | Issue #7 cerrado: `serving.py` (lógica de carga y predicción, testeable sin Streamlit) + `serve.py` (UI), servicio `serve` en compose con montaje `:ro`, precedencia `--model-uri` > `PENGUINS_MODEL_URI` > último artefacto. 12 tests nuevos con `AppTest`; suite en 46. Se agrega el capítulo §6: el ciclo local queda completo (train → artefacto → UI). |
| 2026-11-13 | Issue #8 cerrado: `storage.py` abstrae local y S3; `load_dataframe`, `dataset_fingerprint`, `train` y `serve` aceptan `s3://`. El artefacto se publica con `manifest.json` al final y `serve` toma el run más reciente si la URI termina en `/`. Verificado contra AWS real con perfil SSO; 59 tests (13 con moto). El bucket se destruyó tras la verificación. Se agrega §6 "Servir desde S3". |
| 2026-11-15 | Issue #9 construido: 3 repositorios ECR (`pinguinos/train`, `pinguinos/serve`, `pinguinos/jupyter`) con scan on push, lifecycle untagged a 14 días y `DESTROY` + `empty_on_delete`; 5 tests de CDK. `build-and-push.sh` publica las imágenes con tag SHA y aísla las credenciales en un `DOCKER_CONFIG` temporal que se borra al salir. Se agrega §5 "Publicar en ECR". |
| 2026-11-18 | Issue #10 construido: EC2 `t3.micro` (AL2023) en subred pública sin reglas de entrada, EBS `gp3` 30 GB cifrado, IMDSv2, instance profile con `AmazonSSMManagedInstanceCore` + S3 por prefijo, y auto-stop con la asociación `AWS-StopEC2Instance` a las 05:00 UTC. La VPC se inyecta para poder testear sin red; 12 tests de CDK. El primer deploy falló porque SSM exige `Targets` junto a `AutomationTargetParameterName` y, para runbooks de Automation, la key es `ParameterValues`; CloudFormation revirtió el create y el stack no queda en la cuenta. Se agrega §8 "La máquina de desarrollo". |
| 2026-11-24 | Issue #11 construido: JupyterLab corre en un contenedor sobre la EC2, publicado solo en loopback y alcanzado por un túnel SSM (`AWS-StartPortForwardingSession`); bind mounts en `/srv/pinguinos`, `--restart unless-stopped`, Docker habilitado y swap de 2 GB. El hop limit sube a 2 porque el contenedor cruza el bridge de Docker y con 1 no llegaba al IMDS. El rol recibe los permisos mínimos de ECR acotados al repo de Jupyter, y el test de S3 pasa a filtrar por acciones `s3:` porque `GetAuthorizationToken` exige `*`. `scripts/pull-jupyter.sh` automatizaba login, pull y verificación del label de revisión (reemplazado en #12 por `scripts/remoto/instance-deploy.sh`). Verificado en la instancia: pull, túnel y notebook contra S3. 22 tests de CDK. Se agrega §8 "Jupyter vive en un contenedor". |
| 2026-11-27 | Issue #12 construido: MLflow corre en un contenedor sobre la misma EC2, con SQLite y artefactos en `/srv/pinguinos/mlflow` y solo loopback (`127.0.0.1:5000`) alcanzado por túnel SSM. Jupyter lo ve como `mlflow:5000` por la red Docker. La imagen usa `--workers=1` porque los 4 workers por defecto llenaban el swap de la t3.micro, y `--allowed-hosts` porque MLflow 3.18 rechaza Host desconocidos. El stack agrega el repo `pinguinos/mlflow` y pull acotado a jupyter+mlflow; bajar `train`/`serve` da `AccessDenied` por diseño. `train` registra parámetros, métricas por fold y artefactos, y el manifest pasa a v2 con `tracking.run_id`. Verificado: dos corridas comparadas (max_depth 5 vs 8) y UI por túnel. Los scripts se separan en `local/` y `remoto/`, con `remote-run.sh` para ejecutar por SSM; se retira `pull-jupyter.sh`. |
| 2026-12-11 | Issue #16 construido: cuatro alarmas sobre un tópico SNS (`pinguinos-alarms`) con suscripción por email. CPU y memoria del servicio al 80% sostenido 15 min; errores de predicción por un `MetricFilter` sobre `prediccion fallida`; y job fallido por `ERROR` en el log, porque ECS no publica exit codes como métrica. Las cuatro usan `notBreaching`: con scale-to-zero no hay métricas de ECS fuera de horario. `serve.py` pasa a loguear los errores, sin lo cual la métrica de predicción valía siempre 0. El email entra por `-c alarm_email` o `PENGUINS_ALARM_EMAIL`, y `run-training.sh` lo propaga para que un deploy de entrenamiento no borre la suscripción. ⬜ verificar en la cuenta: alarmas sin INSUFFICIENT_DATA, mail confirmado y costo del mes. |
| 2026-12-11 | Issue #15 construido: el servicio se apaga a las 17:00 y se enciende a las 09:00 (CDMX) con EventBridge Scheduler. Dos schedules (`pinguinos-serve-on`/`pinguinos-serve-off`) con target universal `ecs:UpdateService` y un rol acotado al ARN del servicio, sin Lambda. `serve-ip.sh` resuelve la IP pública por el ENI y `deploy-serve.sh` lo reusa. El README deja de ser el boilerplate de `cdk init` y documenta el acceso. Verificado con 14 tests del stack; ⬜ verificar el ciclo real de apagado/encendido en la cuenta. |
| 2026-12-10 | Issue #14 construido: el modelo se sirve como servicio ECS Fargate con IP pública. Stack propio (`PinguinosServeStack`) para que los deploys de entrenamiento no toquen su security group. Una tarea, `assign_public_ip` y un solo ingress `8501` desde el `/32` del operador; sin `allowed_ip` el SG queda cerrado. Task role de solo lectura (`s3:GetObject` en `models/*`) porque `PENGUINS_MODEL_URI` va pineada a una run exacta, sin barra final, para no necesitar `s3:ListBucket`. Health check con `python`/`urllib` porque la imagen no trae `curl`; circuit breaker con rollback para no esperar 3 horas ante un arranque fallido. Verificado: health `ok` desde la IP del operador, bloqueado desde otra red, y el log nombra la run servida. Se agrega §6 "El servicio en Fargate". |
| 2026-12-08 | Issue #13 construido: el entrenamiento corre como tarea Fargate efímera. Cluster ECS sin capacidad, SG propio sin reglas de entrada, log group `/ecs/pinguinos/train` con 14 días y dos roles disjuntos: el *execution role* baja la imagen `pinguinos/train:<SHA>` y escribe logs; el *task role* lee `data/raw/*` y escribe `models/*`. La task definition apunta a un tag explícito que entra por contexto de CDK (`-c image_tag=<SHA>`), nunca `latest`. `scripts/local/run-training.sh` verifica que el tag exista en ECR, despliega la task definition, lanza el `run-task`, espera el resultado y muestra log y artefacto. El job no registra en MLflow: el servidor escucha en loopback sobre la EC2 y la procedencia queda en `manifest.json`. 28 tests de CDK. Verificado con un run real en Fargate: task `2fd6a03683cb4d3e9bccd981584b2205`, artefacto en `models/2026-12-09T00-12-20Z/` con accuracy 0.9913 ± 0.0116 y f1_macro 0.9906 ± 0.0121. Se agrega §4 "El entrenamiento como job". |

---

## 14. Referencias

| Documento | Rol |
|---|---|
| `docs/architecture.md` | El *qué*: componentes, decisiones, costos |
| `docs/implementation-plan.md` | El *en qué orden*: 8 fases con criterios de salida |
| `docs/diagrams.md` | Diagramas de topología y flujos de secuencia |
| `docs/how-it-works.md` | Este documento: modelo mental y apuntes de repaso |
| GitHub Issues #1–#18 | El trabajo concreto, uno por corte vertical |

---

## Conceptos que todavía no necesitas

Deliberadamente fuera hasta que el dolor aparezca:

- NAT Gateway, ALB, subredes privadas.
- EKS / Kubernetes.
- SageMaker Training Jobs y Model Registry.
- Múltiples cuentas y AWS Organizations.
- Service mesh, feature store, GPU.

Cada uno resuelve un problema real. Ninguno es el tuyo todavía.
