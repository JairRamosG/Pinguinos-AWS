import json

import aws_cdk as core
import aws_cdk.assertions as assertions

from pinguinos.ci_stack import GithubOidcStack


def _template() -> assertions.Template:
    app = core.App()
    stack = GithubOidcStack(
        app, "ci",
        env=core.Environment(account="792440910424", region="us-east-1"),
    )
    return assertions.Template.from_stack(stack)


def _roles(template: assertions.Template) -> dict[str, dict]:
    # El custom resource del proveedor OIDC trae un rol interno sin RoleName.
    return {
        r["Properties"]["RoleName"]: r["Properties"]
        for r in template.find_resources("AWS::IAM::Role").values()
        if "RoleName" in r["Properties"]
    }


def test_hay_un_rol_por_carril():
    assert set(_roles(_template())) == {"github-ci-train", "github-ci-serve"}


def test_el_subject_usa_el_formato_inmutable_y_solo_main():
    roles = _roles(_template())
    for name in ("github-ci-train", "github-ci-serve"):
        trust = json.dumps(roles[name]["AssumeRolePolicyDocument"])
        # Repo creado despues del 2026-07-15: el sub lleva owner_id y repo_id.
        assert "repo:JairRamosG@109626982/Pinguinos-AWS@1441351215" in trust
        assert "ref:refs/heads/main" in trust
        assert "pull_request" not in trust


def test_la_trust_policy_exige_el_audience_de_sts():
    for role in _roles(_template()).values():
        trust = json.dumps(role["AssumeRolePolicyDocument"])
        assert "sts.amazonaws.com" in trust
        assert "AssumeRoleWithWebIdentity" in trust
        assert "token.actions.githubusercontent.com" in trust


def test_ningun_rol_puede_asumir_el_bootstrap():
    """Los roles solo publican imagenes: no despliegan."""
    template = _template()
    documents = [
        p["Properties"]["PolicyDocument"]
        for p in template.find_resources("AWS::IAM::Policy").values()
    ]
    blob = json.dumps(documents)
    assert "sts:AssumeRole" not in blob
    assert "cloudformation:" not in blob


def test_cada_rol_de_imagen_solo_publica_en_su_repositorio():
    template = _template()
    documents = [
        p["Properties"]["PolicyDocument"]
        for p in template.find_resources("AWS::IAM::Policy").values()
    ]
    push = [d for d in documents if "ecr:PutImage" in json.dumps(d)]
    assert len(push) == 2
    train = next(d for d in push if "pinguinos/train" in json.dumps(d))
    serve = next(d for d in push if "pinguinos/serve" in json.dumps(d))
    assert "pinguinos/serve" not in json.dumps(train)
    assert "pinguinos/train" not in json.dumps(serve)
    for document in push:
        assert "sts:AssumeRole" not in json.dumps(document)
        assert "cloudformation:" not in json.dumps(document)