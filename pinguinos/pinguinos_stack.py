from aws_cdk import (
    Annotations,
    CfnOutput,
    Duration,
    Fn,
    RemovalPolicy,
    Stack,
    Tags,
    aws_cloudwatch as cloudwatch,
    aws_cloudwatch_actions as cloudwatch_actions,
    aws_ecr as ecr,
    aws_ec2 as ec2,
    aws_ecs as ecs,
    aws_iam as iam,
    aws_logs as logs,
    aws_s3 as s3,
    aws_sns as sns,
    aws_sns_subscriptions as subscriptions,
    aws_ssm as ssm
)
from constructs import Construct

STOP_SCHEDULE_UTC = "cron(0 5 * * ? *)" 

class PinguinosStack(Stack):

    def __init__(
            self,
            scope: Construct,
            construct_id: str,
            *,
            vpc: ec2.IVpc | None = None,
            image_tag: str = "unknown",
            alarm_email: str = "",
            **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        # Un solo topico para todas las alarmas del proyecto. Serve lo hereda
        # desde app.py, asi hay una sola suscripcion que confirmar.
        self.alarm_topic = sns.Topic(
            self, "AlarmTopic",
            topic_name="pinguinos-alarms",
            display_name="Pinguinos",
        )

        # --- Bucket para datos y modelos --- 
        bucket = s3.Bucket(
            self,
            "DataBucket",
            bucket_name = f"pinguinos-{self.account}",
            versioned=True,
            encryption=s3.BucketEncryption.S3_MANAGED,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
            removal_policy=RemovalPolicy.DESTROY,
            auto_delete_objects=True,
        )
        # Para que lo herede el otro stack en el app.py
        self.bucket = bucket


        CfnOutput(
            self,
            "BucketName",
            value=bucket.bucket_name)
        
        # --- Repositorios para las imágenes --- 
        repos: dict[str, ecr.Repository] = {}
        for image in ("train", "serve", "jupyter", "mlflow"):
            repo = ecr.Repository(
                self,
                f"{image.capitalize()}Repository",
                repository_name = f"pinguinos/{image}",
                image_scan_on_push=True,
                lifecycle_rules=[
                    ecr.LifecycleRule(
                        description = "Expire untege images after 14 days",
                        tag_status = ecr.TagStatus.UNTAGGED,
                        max_image_age = Duration.days(14)
                    )
                ],
                removal_policy=RemovalPolicy.DESTROY,
                empty_on_delete=True
            )
            repos[image] = repo 
            CfnOutput(
                self, 
                f"{image.capitalize()}RepositoryUri",
                value= repo.repository_uri
                )
            
        # --- VPC de inyección de dependencias para test --- 
        dev_vpc = vpc if vpc is not None else ec2.Vpc.from_lookup(
            self, 
            "DefaultVpc",
            is_default = True
        )
        # para que lo herede el otro stack en el app.py
        self.dev_vpc = dev_vpc

        # --- Grupo de seguridad --- 
        dev_sg = ec2.SecurityGroup(
            self, 
            "DevInstanceSecurityGroup",
            vpc = dev_vpc,
            description = "EC2 dev: sin reglas de entrada, acceso solo con SSM",
            allow_all_outbound = True
        )

        # --- Roles de InstanceProfile para la instancia EC2 hacie el bucket --- 
        dev_role = iam.Role(
            self,
            "DevInstanceRole",
            assumed_by = iam.ServicePrincipal("ec2.amazonaws.com"),
            description = "Instance Profile de la EC2 de desarrollo (SSM + S3 por prefijo)",
            managed_policies = [
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "AmazonSSMManagedInstanceCore"
                )
            ]
        )

        dev_role.add_to_policy(
            iam.PolicyStatement(
                sid = "ListBucket",
                actions=["s3:ListBucket"],
                resources = [bucket.bucket_arn]
            )
        )

        dev_role.add_to_policy(
            iam.PolicyStatement(
                sid = "ReadRawAndModels",
                actions = ["s3:GetObject"],
                resources = [
                    bucket.arn_for_objects("data/raw/*"),
                    bucket.arn_for_objects("models/*")
                ]
            )
        )

        dev_role.add_to_policy(
            iam.PolicyStatement(
                sid = "WriteModels",
                actions = ["s3:PutObject"],
                resources = [bucket.arn_for_objects("models/*")]
            )
        )

        dev_role.add_to_policy(
            iam.PolicyStatement(
                sid = "EcrAuthToken",
                actions = ["ecr:GetAuthorizationToken"],
                resources = ["*"]
            )
        )

        for image in ("jupyter", "mlflow"):
            dev_role.add_to_policy(
                iam.PolicyStatement(
                    sid = f"Pull{image.capitalize()}Image",
                    actions = [
                        "ecr:BatchCheckLayerAvailability",
                        "ecr:GetDownloadUrlForLayer",
                        "ecr:BatchGetImage"
                    ],
                    resources = [repos[image].repository_arn]
                )
            )

        # --- Instancia de desarrollo ---
        dev_instance = ec2.Instance(
            self,
            "DevInstance",
            vpc=dev_vpc,
            vpc_subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PUBLIC),
            instance_type=ec2.InstanceType("t3.micro"),
            role = dev_role,
            machine_image=ec2.MachineImage.latest_amazon_linux2023(),
            security_group=dev_sg,
            associate_public_ip_address=True,
            http_tokens=ec2.HttpTokens.REQUIRED,
            http_put_response_hop_limit=2,
            propagate_tags_to_volume_on_creation=True,
            block_devices=[
                ec2.BlockDevice(
                    device_name="/dev/xvda",
                    volume=ec2.BlockDeviceVolume.ebs(
                        30,
                        volume_type=ec2.EbsDeviceVolumeType.GP3,
                        encrypted=True,
                        delete_on_termination=True,
                    ),
                )
            ],
        )

        # --- Auto-stop nocturno ---
        stop_role = iam.Role(
            self,
            "DevStopAutomationRole",
            assumed_by = iam.ServicePrincipal("ssm.amazonaws.com"),
            description = "Permite a SSM Automation detener la EC2 de desarrollo",
        )

        stop_role.add_to_policy(
            iam.PolicyStatement(
                sid = "DescribeInstances",
                actions = ["ec2:DescribeInstances"],
                resources = ["*"],
            )
        )

        stop_role.add_to_policy(
            iam.PolicyStatement(
                sid="StopDevInstance",
                actions=["ec2:StopInstances"],
                resources=[
                    self.format_arn(
                        service="ec2", resource="instance", resource_name="*"
                    )
                ],
            )
        )

        ssm.CfnAssociation(
            self,
            "DevNightlyStop",
            name="AWS-StopEC2Instance",
            association_name="pinguinos-dev-nightly-stop",
            apply_only_at_cron_interval=True,
            schedule_expression="cron(0 5 * * ? *)",
            automation_target_parameter_name="InstanceId",
            targets=[
                {
                    "key": "ParameterValues",
                    "values": [dev_instance.instance_id],
                }
            ],
            parameters={
                "AutomationAssumeRole": [stop_role.role_arn],
            },
        )
        CfnOutput(
            self,
            "DevInstanceId",
            value = dev_instance.instance_id)

        
        # --- Entrenamiento como job efimero (ECS Fargate) ---
        # Cluster sin capacidad: no hay servicio, no hay nada corriendo ni
        # costo en reposo. Solo el nombre al que se le manda el run-task.
        cluster = ecs.Cluster(
            self, "TrainingCluster", vpc=dev_vpc,
            cluster_name="pinguinos", container_insights_v2=ecs.ContainerInsights.DISABLED,
        )

        # La tarea no recibe trafico: el SG declara el aislamiento sin abrir nada.
        train_sg = ec2.SecurityGroup(
            self, "TrainingSecurityGroup", vpc=dev_vpc,
            description="Train task: sin reglas de entrada, solo salida",
            allow_all_outbound=True,
        )

        # El default de CloudWatch es "nunca expira": 14 dias es el techo de §4.11.
        log_group = logs.LogGroup(
            self, "TrainingLogGroup",
            log_group_name="/ecs/pinguinos/train",
            retention=logs.RetentionDays.TWO_WEEKS,
            removal_policy=RemovalPolicy.DESTROY,
        )

        # --- Alertas del job (issue #16) ---
        # La suscripcion necesita confirmacion manual: AWS manda un mail. Hasta
        # entonces el topico existe pero no entrega. Sin email, el synth avisa
        # en vez de fallar.
        if alarm_email:
            self.alarm_topic.add_subscription(
                subscriptions.EmailSubscription(alarm_email)
            )
        else:
            Annotations.of(self).add_warning(
                "alarm_email vacio: las alarmas se crean pero nadie las recibe."
            )

        # El CLI escribe `ERROR <mensaje>` en cada camino de falla. El filtro
        # convierte ese log en una metrica que se puede alarmar. default_value=0
        # hace que la metrica exista aunque no haya corridas.
        train_errors = logs.MetricFilter(
            self, "TrainingErrors",
            log_group=log_group,
            filter_pattern=logs.FilterPattern.literal("ERROR"),
            metric_namespace="Pinguinos/Train",
            metric_name="TrainingErrors",
            default_value=0,
        )

        train_failed = cloudwatch.Alarm(
            self, "TrainingFailedAlarm",
            alarm_name="pinguinos-train-failed",
            alarm_description="El job de entrenamiento dejo un ERROR en el log",
            metric=train_errors.metric(statistic="Sum", period=Duration.minutes(5)),
            threshold=1,
            evaluation_periods=1,
            comparison_operator=(
                cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD
            ),
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        train_failed.add_alarm_action(
            cloudwatch_actions.SnsAction(self.alarm_topic)
        )

        # Execution role: lo que ECS necesita para ARRANCAR el contenedor.
        execution_role = iam.Role(
            self, "TrainingExecutionRole",
            assumed_by=iam.ServicePrincipal("ecs-tasks.amazonaws.com"),
            description="ECS: pull de la imagen train y escritura de logs",
        )
        execution_role.add_to_policy(iam.PolicyStatement(
            sid="EcrAuthToken",
            actions=["ecr:GetAuthorizationToken"],
            resources=["*"],
        ))
        execution_role.add_to_policy(iam.PolicyStatement(
            sid="PullTrainImage",
            actions=[
                "ecr:BatchCheckLayerAvailability",
                "ecr:GetDownloadUrlForLayer",
                "ecr:BatchGetImage",
            ],
            resources=[repos["train"].repository_arn],
        ))
        execution_role.add_to_policy(iam.PolicyStatement(
            sid="WriteTrainingLogs",
            actions=["logs:CreateLogStream", "logs:PutLogEvents"],
            # Mismo recurso que usa log_group.grant_write(): el ARN del grupo
            # ya trae el ':*' que exige PutLogEvents.
            resources=[log_group.log_group_arn],
        ))

        # Task role: lo que el codigo DENTRO del contenedor puede hacer.
        task_role = iam.Role(
            self, "TrainingTaskRole",
            assumed_by=iam.ServicePrincipal("ecs-tasks.amazonaws.com"),
            description="Codigo de entrenamiento: S3 acotado por prefijo",
        )
        task_role.add_to_policy(iam.PolicyStatement(
            sid="ReadRawData",
            actions=["s3:GetObject"],
            resources=[bucket.arn_for_objects("data/raw/*")],
        ))
        task_role.add_to_policy(iam.PolicyStatement(
            sid="WriteModels",
            actions=["s3:PutObject"],
            resources=[bucket.arn_for_objects("models/*")],
        ))

        # 0.5 vCPU / 1 GB: el dataset son 344 filas y el cuello es el arranque de
        # pandas y sklearn, no el fit.
        task_definition = ecs.FargateTaskDefinition(
            self, "TrainingTaskDefinition",
            family="pinguinos-train",
            cpu=512,
            memory_limit_mib=1024,
            execution_role=execution_role,
            task_role=task_role,
        )

        # La config viaja dentro de la imagen: Dockerfile.base copia configs/.
        # El command solo elige capas de TOML. Un flag suelto por hiperparametro
        # seria una segunda fuente de verdad que nadie versiona.
        task_definition.add_container(
            "train",
            image=ecs.ContainerImage.from_ecr_repository(repos["train"], tag=image_tag),
            command=["--config", "configs/base.toml", "--config", "configs/cloud.toml"],
            logging=ecs.LogDrivers.aws_logs(
                stream_prefix="train",
                log_group=log_group,
            ),
        )

        # El script no adivina nada: lee estos cinco valores del stack.
        public_subnets = dev_vpc.select_subnets(subnet_type=ec2.SubnetType.PUBLIC)

        CfnOutput(self, "TrainingClusterName", value=cluster.cluster_name)
        CfnOutput(self, "TrainingTaskDefinitionArn", value=task_definition.task_definition_arn)
        CfnOutput(self, "TrainingSubnetIds", value=Fn.join(",", public_subnets.subnet_ids))
        CfnOutput(self, "TrainingSecurityGroupId", value=train_sg.security_group_id)
        CfnOutput(self, "TrainingLogGroupName", value=log_group.log_group_name)

        Tags.of(self).add("project", "pinguinos")
        Tags.of(self).add("env", "dev")
        Tags.of(self).add("owner", "jair")