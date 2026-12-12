from aws_cdk import (
    Annotations,
    CfnOutput,
    Duration,
    RemovalPolicy,
    Stack,
    Tags,
    aws_cloudwatch as cloudwatch,
    aws_cloudwatch_actions as cloudwatch_actions,
    aws_ec2 as ec2,
    aws_ecr as ecr,
    aws_ecs as ecs,
    aws_iam as iam,
    aws_logs as logs,
    aws_s3 as s3,
    aws_scheduler as scheduler,
    aws_scheduler_targets as scheduler_targets,
    aws_sns as sns
)
from constructs import Construct

SERVE_REPOSITORY = "pinguinos/serve"
SERVE_PORT = 8501
SERVE_LOG_GROUP = "/ecs/pinguinos/serve"

SERVE_CLUSTER = "pinguinos-serve"
SERVE_SERVICE = "pinguinos-serve"

SERVE_ON_CRON = (15, 0) # 9:00 AM CDMX
SERVE_OFF_CRON= (23, 0) # 5:00 PM CDMX

class PinguinosServeStack(Stack):
    def __init__(
            self,
            scope: Construct,
            construct_id: str,
            *,
            vpc: ec2.IVpc | None = None,
            bucket_name: str = "",
            image_tag: str = "unknown",
            model_run: str = "",
            allowed_ip: str = "",
            alarm_topic: sns.ITopic | None = None,
            **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        # En produccion el topico viene del stack de entrenamiento (una sola
        # suscripcion). El fallback permite desplegar serve solo y en tests.
        topic = alarm_topic or sns.Topic(
            self, "AlarmTopic", topic_name="pinguinos-serve-alarms"
        )


        dev_vpc = vpc if vpc is not None else ec2.Vpc.from_lookup(
            self,
            "DevVpc",
            is_default=True
        )

        bucket = s3.Bucket.from_bucket_name(
            self,
            "ModelsBucket",
            bucket_name or f"pinguinos-{self.account}"
        )

        repo = ecr.Repository.from_repository_name(
            self,
            "ServeRepository",
            SERVE_REPOSITORY
        )

        # Un valor faltante no rompe el synth: deja el servicio seguro pero
        # inutilizable, y el warning dice que falta. Fallar el synth bloquearia
        # tambien `cdk deploy PinguinosStack` y `destroy`.
        if not model_run:
            Annotations.of(self).add_warning(
                "model_run vacio: PENGUINS_MODEL_URI no se define y la UI fallara al cargar."
            )
        if not allowed_ip:
            Annotations.of(self).add_warning(
                "allowed_ip vacio: el servicio no tendra ingress y nadie podra abrirlo."
            )

        # Cluster propio para no acoplar este stack al de entrenamiento.
        cluster = ecs.Cluster(
            self, 
            "ServeCluster", 
            vpc=dev_vpc,
            cluster_name="pinguinos-serve",
            container_insights_v2=ecs.ContainerInsights.DISABLED,
        )

        serve_sg = ec2.SecurityGroup(
            self,
            "ServeSecurityGroup",
            vpc=dev_vpc,
            description="Serve task: 8501 solo desde la IP del operador",
            allow_all_outbound=True,
        )

        if allowed_ip:
            serve_sg.add_ingress_rule(
                ec2.Peer.ipv4(allowed_ip),
                ec2.Port.tcp(SERVE_PORT),
                "Streamlit desde la IP del operador",
            )

        log_group = logs.LogGroup(
            self,
            "ServeLogGroup",
            log_group_name=SERVE_LOG_GROUP,
            retention=logs.RetentionDays.TWO_WEEKS,
            removal_policy=RemovalPolicy.DESTROY,
        )

        execution_role = iam.Role(
            self, "ServeExecutionRole",
            assumed_by=iam.ServicePrincipal("ecs-tasks.amazonaws.com"),
            description="ECS: pull de la imagen serve y escritura de logs",
        )
        execution_role.add_to_policy(iam.PolicyStatement(
            sid="EcrAuthToken",
            actions=["ecr:GetAuthorizationToken"],
            resources=["*"],
        ))
        execution_role.add_to_policy(iam.PolicyStatement(
            sid="PullServeImage",
            actions=[
                "ecr:BatchCheckLayerAvailability",
                "ecr:GetDownloadUrlForLayer",
                "ecr:BatchGetImage",
            ],
            resources=[repo.repository_arn],
        ))
        execution_role.add_to_policy(iam.PolicyStatement(
            sid="WriteServeLogs",
            actions=["logs:CreateLogStream", "logs:PutLogEvents"],
            resources=[log_group.log_group_arn],
        ))

        # Solo lectura. Sin PutObject y sin ListBucket: la URI apunta a una run
        # exacta, asi que no hace falta listar el prefijo.
        task_role = iam.Role(
            self, "ServeTaskRole",
            assumed_by=iam.ServicePrincipal("ecs-tasks.amazonaws.com"),
            description="Codigo de inferencia: solo lectura de models/",
        )
        task_role.add_to_policy(iam.PolicyStatement(
            sid="ReadModels",
            actions=["s3:GetObject"],
            resources=[bucket.arn_for_objects("models/*")],
        ))

        # Como se van a orquestar varias tareas
        task_definition = ecs.FargateTaskDefinition(
            self, "ServeTaskDefinition",
            family="pinguinos-serve",
            cpu=256,
            memory_limit_mib=512,
            execution_role=execution_role,
            task_role=task_role,
        )

        environment = {}
        if model_run:
            # Sin barra final: serving lee model.pkl y manifest.json de esa run
            # exacta con get_object. Con barra final listaria el prefijo.
            environment["PENGUINS_MODEL_URI"] = (
                f"s3://{bucket.bucket_name}/models/{model_run}"
            )

        task_definition.add_container(
            "serve",
            image=ecs.ContainerImage.from_ecr_repository(repo, tag=image_tag),
            port_mappings=[
                ecs.PortMapping(container_port=SERVE_PORT, protocol=ecs.Protocol.TCP)
            ],
            environment=environment,
            logging=ecs.LogDrivers.aws_logs(
                stream_prefix="serve",
                log_group=log_group,
            ),
            # La imagen es python-slim: no hay curl. urllib siempre esta.
            health_check=ecs.HealthCheck(
                command=[
                    "CMD-SHELL",
                    'python -c "import urllib.request; '
                    "urllib.request.urlopen('http://127.0.0.1:8501/_stcore/health', "
                    'timeout=3)"',
                ],
                interval=Duration.seconds(30),
                timeout=Duration.seconds(5),
                retries=3,
                start_period=Duration.seconds(60),
            ),
        )

        service = ecs.FargateService(
            self, "ServeService",
            cluster=cluster,
            task_definition=task_definition,
            service_name="pinguinos-serve",
            desired_count=1,
            assign_public_ip=True,
            vpc_subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PUBLIC),
            security_groups=[serve_sg],
            min_healthy_percent=0,
            max_healthy_percent=100,
            circuit_breaker=ecs.DeploymentCircuitBreaker(rollback=True),
        )

        # Enciende y apaga el servicio sin deploy.
        def _schedule(
            construct_id: str,
            name: str,
            description: str,
            hour: int,
            minute: int,
            desired_count: int,
        ) -> scheduler.Schedule:
            return scheduler.Schedule(
                self, construct_id,
                schedule_name=name,
                description=description,
                schedule=scheduler.ScheduleExpression.cron(
                    hour=str(hour),
                    minute=str(minute)
                ),
                target=scheduler_targets.Universal(
                    service="ecs",
                    action="updateService",
                    # El target universal manda el payload tal cual al API de
                    # ECS: los campos van en PascalCase (Service, Cluster,
                    # DesiredCount), no como los flags de la CLI.
                    input=scheduler.ScheduleTargetInput.from_object({
                        "Service": service.service_name,
                        "Cluster": cluster.cluster_name,
                        "DesiredCount": desired_count,
                    }),
                    policy_statements=[iam.PolicyStatement(
                        actions=["ecs:UpdateService"],
                        resources=[service.service_arn],
                    )],
                ),
            )

        _schedule(
            "ServeOnSchedule", "pinguinos-serve-on",
            "Enciende el servicio de inferencia 9:00 AM CDMX",
            *SERVE_ON_CRON, desired_count=1,
        )
        _schedule(
            "ServeOffSchedule", "pinguinos-serve-off",
            "Apaga el servicio de inferencia 5:00 PM CDMX",
            *SERVE_OFF_CRON, desired_count=0,
        )

        # --- Alarmas del servicio (issue #16) ---
        def _service_alarm(
            construct_id: str,
            name: str,
            description: str,
            metric: cloudwatch.IMetric,
        ) -> cloudwatch.Alarm:
            alarm = cloudwatch.Alarm(
                self, construct_id,
                alarm_name=name,
                alarm_description=description,
                metric=metric,
                threshold=80,
                evaluation_periods=3,
                comparison_operator=(
                    cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD
                ),
                # Con scale-to-zero no hay metrica fuera de horario: sin esto la
                # alarma queda en INSUFFICIENT_DATA media vida.
                treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
            )
            alarm.add_alarm_action(cloudwatch_actions.SnsAction(topic))
            return alarm

        # 3 periodos de 5 min: el arranque del contenedor sube CPU al 100%
        # mientras carga pandas y sklearn. Con 1 periodo, cada deploy alerta.
        _service_alarm(
            "ServeCpuAlarm", "pinguinos-serve-cpu",
            "CPU del servicio de inferencia por encima del 80%",
            service.metric_cpu_utilization(),
        )
        _service_alarm(
            "ServeMemoryAlarm", "pinguinos-serve-memory",
            "Memoria del servicio de inferencia por encima del 80%",
            service.metric_memory_utilization(),
        )

        # serve.py loguea "prediccion fallida: ..." cuando predict() revienta.
        prediction_errors = logs.MetricFilter(
            self, "PredictionErrors",
            log_group=log_group,
            filter_pattern=logs.FilterPattern.literal("prediccion fallida"),
            metric_namespace="Pinguinos/Serve",
            metric_name="PredictionErrors",
            default_value=0,
        )

        errors_alarm = cloudwatch.Alarm(
            self, "PredictionErrorsAlarm",
            alarm_name="pinguinos-serve-errors",
            alarm_description="Una prediccion fallo en la UI",
            metric=prediction_errors.metric(
                statistic="Sum", period=Duration.minutes(5)
            ),
            threshold=1,
            evaluation_periods=1,
            comparison_operator=(
                cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD
            ),
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        errors_alarm.add_alarm_action(cloudwatch_actions.SnsAction(topic))

        CfnOutput(self, "ServeClusterName", value=cluster.cluster_name)
        CfnOutput(self, "ServeServiceName", value=service.service_name)
        CfnOutput(self, "ServeSecurityGroupId", value=serve_sg.security_group_id)

        Tags.of(self).add("project", "pinguinos")
        Tags.of(self).add("env", "dev")
        Tags.of(self).add("owner", "jair")