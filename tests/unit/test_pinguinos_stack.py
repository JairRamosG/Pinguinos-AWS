import json

import aws_cdk as core
import aws_cdk.assertions as assertions
from aws_cdk import aws_ec2 as ec2

from pinguinos.pinguinos_stack import PinguinosStack


def _template(
    image_tag: str = "abc1234",
    alarm_email: str = "",
) -> assertions.Template:
    app = core.App()

    network = core.Stack(app, "network")
    vpc = ec2.Vpc(
        network,
        "TestVpc",
        max_azs=2,
        nat_gateways=0,
        subnet_configuration=[
            ec2.SubnetConfiguration(name="public", subnet_type=ec2.SubnetType.PUBLIC)
        ],
    )

    stack = PinguinosStack(
        app, "pinguinos", vpc=vpc, image_tag=image_tag, alarm_email=alarm_email
    )
    return assertions.Template.from_stack(stack)


def test_solo_hay_un_bucket():
    template = _template()
    template.resource_count_is("AWS::S3::Bucket", 1)


def test_bucket_privado_y_versionado():
    template = _template()
    template.has_resource_properties("AWS::S3::Bucket", {
        "VersioningConfiguration": {"Status": "Enabled"},
        "PublicAccessBlockConfiguration": {
            "BlockPublicAcls": True,
            "BlockPublicPolicy": True,
            "IgnorePublicAcls": True,
            "RestrictPublicBuckets": True,
        },
    })

def test_bucket_se_borra_con_el_stack():
    template = _template()
    buckets = template.find_resources("AWS::S3::Bucket")
    assert len(buckets) == 1
    bucket = next(iter(buckets.values()))
    assert bucket["DeletionPolicy"] == "Delete"
    assert bucket["UpdateReplacePolicy"] == "Delete"

def test_ecr_escanea_al_push():
    template = _template()
    for repo in template.find_resources("AWS::ECR::Repository").values():
        props = repo["Properties"]
        assert props["ImageScanningConfiguration"] == {"ScanOnPush": True}


def test_lifecycle_expira_untagged_a_14_dias():
    template = _template()
    for repo in template.find_resources("AWS::ECR::Repository").values():
        text = repo["Properties"]["LifecyclePolicy"]["LifecyclePolicyText"]
        policy = json.loads(text)
        rule = policy["rules"][0]
        assert rule["selection"]["tagStatus"] == "untagged"
        assert rule["selection"]["countType"] == "sinceImagePushed"
        assert rule["selection"]["countNumber"] == 14
        assert rule["selection"]["countUnit"] == "days"


def test_los_repositorios_se_borran_con_el_stack():
    template = _template()
    for repo in template.find_resources("AWS::ECR::Repository").values():
        assert repo["DeletionPolicy"] == "Delete"
        assert repo["UpdateReplacePolicy"] == "Delete"


def _instancia(template: assertions.Template) -> dict:
    instances = template.find_resources("AWS::EC2::Instance")
    assert len(instances) == 1, f"Se esperaba una EC2, hay {len(instances)}"
    return next(iter(instances.values()))

def _rol_para(template: assertions.Template, servicio: str) -> tuple[str, dict]:
    for logical_id, role in template.find_resources("AWS::IAM::Role").items():
        trust = json.dumps(role["Properties"]["AssumeRolePolicyDocument"])
        if servicio in trust:
            return logical_id, role
    raise AssertionError(f"No hay rol asumible por {servicio}")


def _statements_de_rol(template: assertions.Template, logical_id: str) -> list[dict]:
    """Junta los statements inline y los de las políticas adjuntas.

    `Role.add_to_policy()` no escribe `Policies` dentro del rol: crea un
    `AWS::IAM::Policy` aparte con `Roles: [{Ref: <rol>}]`. Buscar solo en
    `Properties.Policies` del rol deja fuera justamente esos permisos.
    """
    role = template.find_resources("AWS::IAM::Role")[logical_id]
    statements: list[dict] = []
    for policy in role["Properties"].get("Policies", []):
        statements.extend(policy["PolicyDocument"]["Statement"])
    for policy in template.find_resources("AWS::IAM::Policy").values():
        attached = policy["Properties"].get("Roles", [])
        if {"Ref": logical_id} in attached:
            statements.extend(policy["Properties"]["PolicyDocument"]["Statement"])
    return statements


def _statements_del_rol(template: assertions.Template, servicio: str) -> list[dict]:
    logical_id, _ = _rol_para(template, servicio)
    return _statements_de_rol(template, logical_id)


def _task_definition(template: assertions.Template) -> dict:
    tds = template.find_resources("AWS::ECS::TaskDefinition")
    assert len(tds) == 1, f"Se esperaba una task definition, hay {len(tds)}"
    return next(iter(tds.values()))


def _contenedor(template: assertions.Template) -> dict:
    return _task_definition(template)["Properties"]["ContainerDefinitions"][0]


def _rol_de_la_task(template: assertions.Template, atributo: str) -> tuple[str, dict]:
    logical_id = _task_definition(template)["Properties"][atributo]["Fn::GetAtt"][0]
    return logical_id, template.find_resources("AWS::IAM::Role")[logical_id]


def _by_sid(template: assertions.Template, atributo: str) -> dict:
    logical_id, _ = _rol_de_la_task(template, atributo)
    return {s.get("Sid"): s for s in _statements_de_rol(template, logical_id)}


def test_hay_una_ec2_t3_micro():
    template = _template()
    template.resource_count_is("AWS::EC2::Instance", 1)
    assert _instancia(template)["Properties"]["InstanceType"] == "t3.micro"


def test_ec2_sin_keypair():
    template = _template()
    assert "KeyName" not in _instancia(template)["Properties"]


def test_ec2_exige_imdsv2():
    template = _template()
    metadata = _instancia(template)["Properties"]["MetadataOptions"]
    assert metadata["HttpTokens"] == "required"
    assert metadata["HttpPutResponseHopLimit"] == 2


def test_disco_raiz_30_gb_gp3_cifrado_y_se_borra_con_la_instancia():
    template = _template()
    mapping = _instancia(template)["Properties"]["BlockDeviceMappings"][0]
    assert mapping["DeviceName"] == "/dev/xvda"
    ebs = mapping["Ebs"]
    assert ebs["VolumeSize"] == 30
    assert ebs["VolumeType"] == "gp3"
    assert ebs["Encrypted"] is True
    assert ebs["DeleteOnTermination"] is True


def test_ningun_security_group_acepta_ingress():
    template = _template()
    template.resource_count_is("AWS::EC2::SecurityGroupIngress", 0)
    sgs = template.find_resources("AWS::EC2::SecurityGroup")
    assert len(sgs) == 2  # EC2 dev + train
    for sg in sgs.values():
        assert "SecurityGroupIngress" not in sg["Properties"]


def test_rol_de_instancia_con_ssm():
    template = _template()
    _, role = _rol_para(template, "ec2.amazonaws.com")
    assert "AmazonSSMManagedInstanceCore" in json.dumps(role["Properties"])


def test_la_instancia_tiene_instance_profile():
    template = _template()
    template.resource_count_is("AWS::IAM::InstanceProfile", 1)
    assert "IamInstanceProfile" in _instancia(template)["Properties"]


def test_auto_stop_nocturno():
    template = _template()
    associations = template.find_resources("AWS::SSM::Association")
    assert len(associations) == 1
    props = next(iter(associations.values()))["Properties"]
    assert props["Name"] == "AWS-StopEC2Instance"
    assert props["ScheduleExpression"] == "cron(0 5 * * ? *)"
    assert props["ApplyOnlyAtCronInterval"] is True
    assert props["AutomationTargetParameterName"] == "InstanceId"
    target = props["Targets"][0]
    assert target["Key"] == "ParameterValues"
    assert len(target["Values"]) == 1
    assert "DevInstance" in target["Values"][0]["Ref"]
    assert "AutomationAssumeRole" in props["Parameters"]
    assert "InstanceId" not in props["Parameters"]


def test_el_rol_de_parada_solo_detiene_instancias():
    template = _template()
    policies = json.dumps(_statements_del_rol(template, "ssm.amazonaws.com"))
    assert "ec2:StopInstances" in policies
    assert "instance/*" in policies


def test_la_instancia_lleva_los_tags_del_proyecto():
    template = _template()
    tags = {t["Key"]: t["Value"] for t in _instancia(template)["Properties"]["Tags"]}
    assert tags["project"] == "pinguinos"
    assert tags["env"] == "dev"
    assert tags["owner"] == "jair"


def test_exporta_el_id_de_la_instancia():
    template = _template()
    assert "DevInstanceId" in json.dumps(template.find_outputs("*"))

def test_rol_s3_acotado_por_prefijo():
    template = _template()
    statements = _statements_del_rol(template, "ec2.amazonaws.com")
    s3 = [s for s in statements if "s3:" in json.dumps(s.get("Action", ""))]
    policies = json.dumps(s3)
    assert "s3:GetObject" in policies
    assert "s3:PutObject" in policies
    assert "data/raw/*" in policies
    assert "models/*" in policies
    assert '"Resource": "*"' not in policies

def test_rol_puede_descargar_la_imagen_de_jupyter():
    template = _template()
    statements = _statements_del_rol(template, "ec2.amazonaws.com")
    pull = next(s for s in statements if s.get("Sid") == "PullJupyterImage")
    assert set(pull["Action"]) == {
        "ecr:BatchCheckLayerAvailability",
        "ecr:GetDownloadUrlForLayer",
        "ecr:BatchGetImage",
    }

    resource = pull["Resource"]
    assert isinstance(resource, dict)
    logical_id, attribute = resource["Fn::GetAtt"]
    assert attribute == "Arn"

    repos = template.find_resources("AWS::ECR::Repository")
    assert logical_id in repos
    assert repos[logical_id]["Properties"]["RepositoryName"] == "pinguinos/jupyter"

def test_hay_cuatro_repositorios_con_los_nombres_esperados():
    template = _template()
    template.resource_count_is("AWS::ECR::Repository", 4)
    names = {
        repo["Properties"]["RepositoryName"]
        for repo in template.find_resources("AWS::ECR::Repository").values()
    }
    assert names == {
        "pinguinos/train", "pinguinos/serve", "pinguinos/jupyter", "pinguinos/mlflow",
    }


def test_rol_puede_descargar_la_imagen_de_mlflow():
    template = _template()
    pull = next(
        s for s in _statements_del_rol(template, "ec2.amazonaws.com")
        if s.get("Sid") == "PullMlflowImage"
    )
    assert set(pull["Action"]) == {
        "ecr:BatchCheckLayerAvailability", "ecr:GetDownloadUrlForLayer", "ecr:BatchGetImage",
    }
    logical_id, attribute = pull["Resource"]["Fn::GetAtt"]
    assert attribute == "Arn"
    repos = template.find_resources("AWS::ECR::Repository")
    assert repos[logical_id]["Properties"]["RepositoryName"] == "pinguinos/mlflow"


def test_hay_un_cluster_ecs_sin_capacidad():
    _template().resource_count_is("AWS::ECS::Cluster", 1)


def test_la_task_es_fargate_con_la_imagen_del_sha():
    props = _task_definition(_template(image_tag="abc1234"))["Properties"]
    assert props["RequiresCompatibilities"] == ["FARGATE"]
    assert props["Cpu"] == "512"
    assert props["Memory"] == "1024"
    # La URI del repo es un token (Fn::Join), no un literal: se busca el tag.
    assert ":abc1234" in json.dumps(_contenedor(_template())["Image"])


def test_el_comando_usa_base_y_cloud():
    assert _contenedor(_template())["Command"] == [
        "--config", "configs/base.toml", "--config", "configs/cloud.toml",
    ]


def test_el_log_group_expira_a_los_14_dias():
    groups = _template().find_resources("AWS::Logs::LogGroup")
    assert len(groups) == 1
    group = next(iter(groups.values()))
    assert group["Properties"]["RetentionInDays"] == 14
    assert group["DeletionPolicy"] == "Delete"


def test_el_execution_role_solo_baja_train_y_escribe_logs():
    template = _template()
    _, role = _rol_de_la_task(template, "ExecutionRoleArn")
    assert "ecs-tasks.amazonaws.com" in json.dumps(
        role["Properties"]["AssumeRolePolicyDocument"]
    )

    by_sid = _by_sid(template, "ExecutionRoleArn")
    assert set(by_sid["PullTrainImage"]["Action"]) == {
        "ecr:BatchCheckLayerAvailability", "ecr:GetDownloadUrlForLayer", "ecr:BatchGetImage",
    }
    assert set(by_sid["WriteTrainingLogs"]["Action"]) == {
        "logs:CreateLogStream", "logs:PutLogEvents",
    }
    # El rol que arranca el contenedor no toca S3.
    assert not any("s3:" in json.dumps(s.get("Action", "")) for s in by_sid.values())


def test_el_task_role_solo_toca_s3_por_prefijo():
    by_sid = _by_sid(_template(), "TaskRoleArn")
    assert by_sid["ReadRawData"]["Action"] == "s3:GetObject"
    assert by_sid["WriteModels"]["Action"] == "s3:PutObject"
    assert "data/raw/*" in json.dumps(by_sid["ReadRawData"]["Resource"])
    assert "models/*" in json.dumps(by_sid["WriteModels"]["Resource"])
    # El codigo del job no administra ECR ni recibe un recurso comodin.
    assert not any("ecr:" in json.dumps(s.get("Action", "")) for s in by_sid.values())
    assert '"Resource": "*"' not in json.dumps(list(by_sid.values()))


def test_exporta_lo_que_necesita_el_script():
    outputs = json.dumps(_template().find_outputs("*"))
    for key in ("TrainingClusterName", "TrainingTaskDefinitionArn", "TrainingSubnetIds",
                "TrainingSecurityGroupId", "TrainingLogGroupName"):
        assert key in outputs

def test_hay_un_topico_y_una_suscripcion_por_email():
    template = _template(alarm_email="ops@example.com")
    template.resource_count_is("AWS::SNS::Topic", 1)
    subs = template.find_resources("AWS::SNS::Subscription")
    assert len(subs) == 1
    assert next(iter(subs.values()))["Properties"]["Protocol"] == "email"


def test_sin_email_no_hay_suscripcion_pero_si_topico():
    template = _template(alarm_email="")
    template.resource_count_is("AWS::SNS::Topic", 1)
    template.resource_count_is("AWS::SNS::Subscription", 0)


def test_la_alarma_del_job_usa_la_metrica_del_log():
    template = _template()
    filters = template.find_resources("AWS::Logs::MetricFilter")
    assert len(filters) == 1
    transform = next(iter(filters.values()))["Properties"]["MetricTransformations"][0]
    assert transform["MetricName"] == "TrainingErrors"
    assert transform["MetricNamespace"] == "Pinguinos/Train"

    alarms = template.find_resources("AWS::CloudWatch::Alarm")
    alarm = next(iter(alarms.values()))["Properties"]
    assert alarm["MetricName"] == "TrainingErrors"
    assert alarm["Threshold"] == 1
    assert alarm["TreatMissingData"] == "notBreaching"
    assert alarm["AlarmActions"]