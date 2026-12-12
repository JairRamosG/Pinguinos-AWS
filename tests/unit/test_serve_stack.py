import json

import aws_cdk as core
import aws_cdk.assertions as assertions
from aws_cdk import aws_ec2 as ec2

from pinguinos.serve_stack import PinguinosServeStack


def _template(
    image_tag: str = "abc1234",
    model_run: str = "2026-12-09T00-12-20Z",
    allowed_ip: str = "203.0.113.7/32",
    bucket_name: str = "pinguinos-792440910424",
) -> assertions.Template:
    app = core.App()
    vpc = ec2.Vpc(
        core.Stack(app, "network"),
        "TestVpc", max_azs=2, nat_gateways=0,
        subnet_configuration=[
            ec2.SubnetConfiguration(name="public", subnet_type=ec2.SubnetType.PUBLIC)
        ],
    )
    stack = PinguinosServeStack(
        app, "serve", vpc=vpc, bucket_name=bucket_name,
        image_tag=image_tag, model_run=model_run, allowed_ip=allowed_ip,
    )
    return assertions.Template.from_stack(stack)


def _task_definition(template: assertions.Template) -> dict:
    tds = template.find_resources("AWS::ECS::TaskDefinition")
    assert len(tds) == 1
    return next(iter(tds.values()))


def _contenedor(template: assertions.Template) -> dict:
    return _task_definition(template)["Properties"]["ContainerDefinitions"][0]


def _rol_de_la_task(template: assertions.Template, atributo: str) -> tuple[str, dict]:
    logical_id = _task_definition(template)["Properties"][atributo]["Fn::GetAtt"][0]
    return logical_id, template.find_resources("AWS::IAM::Role")[logical_id]


def _sg_ingress(template: assertions.Template) -> list[dict]:
    """CDK inlinea add_ingress_rule en el SG; no crea SecurityGroupIngress."""
    rules: list[dict] = []
    for sg in template.find_resources("AWS::EC2::SecurityGroup").values():
        rules.extend(sg["Properties"].get("SecurityGroupIngress", []))
    return rules


def _statements(template: assertions.Template, logical_id: str) -> list[dict]:
    role = template.find_resources("AWS::IAM::Role")[logical_id]
    statements: list[dict] = []
    for policy in role["Properties"].get("Policies", []):
        statements.extend(policy["PolicyDocument"]["Statement"])
    for policy in template.find_resources("AWS::IAM::Policy").values():
        if {"Ref": logical_id} in policy["Properties"].get("Roles", []):
            statements.extend(policy["Properties"]["PolicyDocument"]["Statement"])
    return statements


def test_el_servicio_tiene_una_tarea_con_ip_publica():
    template = _template()
    template.resource_count_is("AWS::ECS::Service", 1)
    service = next(iter(template.find_resources("AWS::ECS::Service").values()))
    assert service["Properties"]["DesiredCount"] == 1
    assert service["Properties"]["LaunchType"] == "FARGATE"
    awsvpc = service["Properties"]["NetworkConfiguration"]["AwsvpcConfiguration"]
    assert awsvpc["AssignPublicIp"] == "ENABLED"


def test_el_sg_solo_abre_8501_desde_tu_ip():
    rules = _sg_ingress(_template())
    assert len(rules) == 1
    rule = rules[0]
    assert rule["FromPort"] == 8501
    assert rule["ToPort"] == 8501
    assert rule["IpProtocol"] == "tcp"
    assert rule["CidrIp"] == "203.0.113.7/32"


def test_sin_ip_no_hay_ingress():
    assert _sg_ingress(_template(allowed_ip="")) == []


def test_el_task_role_solo_lee_models():
    template = _template()
    logical_id, _ = _rol_de_la_task(template, "TaskRoleArn")
    statements = _statements(template, logical_id)
    by_sid = {s.get("Sid"): s for s in statements}
    assert by_sid["ReadModels"]["Action"] == "s3:GetObject"
    assert "models/*" in json.dumps(by_sid["ReadModels"]["Resource"])
    blob = json.dumps(statements)
    for forbidden in ("s3:PutObject", "s3:DeleteObject", "s3:ListBucket",
                        "ListObjects", "list_objects"):
        assert forbidden not in blob


def test_el_execution_role_no_toca_s3():
    template = _template()
    logical_id, _ = _rol_de_la_task(template, "ExecutionRoleArn")
    assert not any(
        "s3:" in json.dumps(s.get("Action", ""))
        for s in _statements(template, logical_id)
    )


def test_el_model_uri_apunta_a_una_run_sin_barra_final():
    template = _template()
    environment = {e["Name"]: e["Value"] for e in _contenedor(template)["Environment"]}
    uri = environment["PENGUINS_MODEL_URI"]
    assert uri == "s3://pinguinos-792440910424/models/2026-12-09T00-12-20Z"
    assert not uri.endswith("/")


def test_el_contenedor_expone_8501_y_tiene_health_check():
    template = _template()
    container = _contenedor(template)
    assert container["PortMappings"][0]["ContainerPort"] == 8501
    health = container["HealthCheck"]
    assert "/_stcore/health" in json.dumps(health["Command"])


def test_el_log_group_expira_a_los_14_dias():
    template = _template()
    groups = template.find_resources("AWS::Logs::LogGroup")
    assert len(groups) == 1
    group = next(iter(groups.values()))
    assert group["Properties"]["RetentionInDays"] == 14
    assert group["DeletionPolicy"] == "Delete"


def test_reemplazar_la_tarea_no_deja_dos_corriendo():
    template = _template()
    service = next(iter(template.find_resources("AWS::ECS::Service").values()))
    config = service["Properties"]["DeploymentConfiguration"]
    assert config["MinimumHealthyPercent"] == 0
    assert config["MaximumPercent"] == 100
    assert config["DeploymentCircuitBreaker"]["Rollback"] is True

def _schedules(template: assertions.Template) -> dict[str, dict]:
    return template.find_resources("AWS::Scheduler::Schedule")


def _target_arn(schedule: dict) -> str:
    """El ARN trae `AWS::Partition` como token; se resuelve a 'aws'."""
    arn = schedule["Properties"]["Target"]["Arn"]
    if isinstance(arn, str):
        return arn
    return "".join(
        part if isinstance(part, str) else "aws"
        for part in arn["Fn::Join"][1]
    )


def _target_input(schedule: dict) -> dict:
    """El input es Fn::Join cuando service/cluster son tokens."""
    value = schedule["Properties"]["Target"]["Input"]
    if isinstance(value, dict):
        value = "".join(
            part if isinstance(part, str) else "TOKEN"
            for part in value["Fn::Join"][1]
        )
    return json.loads(value)


def test_hay_un_schedule_de_encendido_y_uno_de_apagado():
    names = {s["Properties"]["Name"] for s in _schedules(_template()).values()}
    assert names == {"pinguinos-serve-on", "pinguinos-serve-off"}


def test_los_schedules_invocan_update_service_de_ecs():
    for schedule in _schedules(_template()).values():
        assert _target_arn(schedule) == "arn:aws:scheduler:::aws-sdk:ecs:updateService"


def test_el_schedule_de_la_manana_enciende_y_el_de_la_noche_apaga():
    by_name = {s["Properties"]["Name"]: s for s in _schedules(_template()).values()}
    on_schedule = by_name["pinguinos-serve-on"]
    off = _target_input(by_name["pinguinos-serve-off"])
    on = _target_input(on_schedule)
    assert (on["DesiredCount"], off["DesiredCount"]) == (1, 0)
    # service y cluster son tokens: se verifican por el recurso que referencian
    raw = json.dumps(on_schedule["Properties"]["Target"]["Input"])
    assert "ServeService" in raw
    assert "ServeCluster" in raw


def test_los_schedules_corren_en_utc_a_la_hora_esperada():
    by_name = {s["Properties"]["Name"]: s for s in _schedules(_template()).values()}
    assert by_name["pinguinos-serve-on"]["Properties"]["ScheduleExpression"] == (
        "cron(0 15 * * ? *)"
    )
    assert by_name["pinguinos-serve-off"]["Properties"]["ScheduleExpression"] == (
        "cron(0 23 * * ? *)"
    )


def test_el_rol_del_scheduler_solo_actualiza_el_servicio():
    template = _template()
    logical_id = next(
        lid for lid, role in template.find_resources("AWS::IAM::Role").items()
        if "scheduler.amazonaws.com" in json.dumps(
            role["Properties"]["AssumeRolePolicyDocument"]
        )
    )
    statements = _statements(template, logical_id)
    blob = json.dumps(statements)
    assert "ecs:UpdateService" in blob
    assert "iam:PassRole" not in blob
    assert "ecs:UpdateService" in json.dumps(
        [s.get("Action") for s in statements]
    )

def test_hay_alarmas_de_cpu_y_memoria():
    alarms = _template().find_resources("AWS::CloudWatch::Alarm")
    ecs = [
        a["Properties"] for a in alarms.values()
        if a["Properties"]["Namespace"] == "AWS/ECS"
    ]
    assert {a["MetricName"] for a in ecs} == {"CPUUtilization", "MemoryUtilization"}
    assert all(
        a["Properties"]["TreatMissingData"] == "notBreaching"
        for a in alarms.values()
    )


def test_la_alarma_de_errores_usa_la_metrica_de_prediccion():
    template = _template()
    filters = template.find_resources("AWS::Logs::MetricFilter")
    transform = next(iter(filters.values()))["Properties"]["MetricTransformations"][0]
    assert transform["MetricName"] == "PredictionErrors"
    assert transform["MetricNamespace"] == "Pinguinos/Serve"

    alarms = {
        a["Properties"]["AlarmName"]: a["Properties"]
        for a in template.find_resources("AWS::CloudWatch::Alarm").values()
    }
    assert alarms["pinguinos-serve-errors"]["MetricName"] == "PredictionErrors"
    assert alarms["pinguinos-serve-errors"]["Threshold"] == 1


def test_el_patron_del_filtro_coincide_con_el_log_de_serve():
    """El filter pattern compara texto literal: si el log cambia, la metrica muere."""
    from pathlib import Path

    source = (
        Path(__file__).resolve().parents[2] / "src/penguins_ml/serve.py"
    ).read_text(encoding="utf-8")
    assert "prediccion fallida" in source


def test_las_alarmas_publican_al_topico():
    template = _template()
    for alarm in template.find_resources("AWS::CloudWatch::Alarm").values():
        assert alarm["Properties"]["AlarmActions"]