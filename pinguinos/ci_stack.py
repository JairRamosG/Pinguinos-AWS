from aws_cdk import (
    CfnOutput,
    Stack,
    Tags,
    aws_iam as iam,
)
from constructs import Construct

# El repo se creo despues del 2026-07-15, asi que GitHub firma el `sub` con el
# formato inmutable: nombres + owner_id + repo_id. Sin los IDs, STS rechaza el
# token con "Not authorized to perform sts:AssumeRoleWithWebIdentity".
GITHUB_OWNER = "JairRamosG"
GITHUB_OWNER_ID = "109626982"
GITHUB_REPO_NAME = "Pinguinos-AWS"
GITHUB_REPO_ID = "1441351215"
GITHUB_REPO = f"{GITHUB_OWNER}/{GITHUB_REPO_NAME}"
GITHUB_SUBJECT = (
    f"repo:{GITHUB_OWNER}@{GITHUB_OWNER_ID}/{GITHUB_REPO_NAME}@{GITHUB_REPO_ID}"
)
GITHUB_OIDC = "token.actions.githubusercontent.com"
BOOTSTRAP_QUALIFIER = "hnb659fds"
BOOTSTRAP_ROLES = ("deploy", "file-publishing", "image-publishing", "lookup")
PUSH_ACTIONS = (
    # Subir capas.
    "ecr:BatchCheckLayerAvailability",
    "ecr:InitiateLayerUpload",
    "ecr:UploadLayerPart",
    "ecr:CompleteLayerUpload",
    "ecr:PutImage",
    # Docker hace un HEAD del manifiesto antes de escribir el tag: sin esto,
    # el push sube las capas y muere con "403 Forbidden" al final.
    "ecr:BatchGetImage",
)


class GithubOidcStack(Stack):

    def __init__(
            self,
            scope: Construct,
            construct_id: str,
            **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        # Sin thumbprints explicitos, CDK los obtiene con un custom resource.
        # Fijar el thumbprint a mano es una bomba de tiempo: rota.
        provider = iam.OpenIdConnectProvider(
            self, "GithubProvider",
            url=f"https://{GITHUB_OIDC}",
            client_ids=["sts.amazonaws.com"],
        )

        def _trust(subject: str) -> iam.FederatedPrincipal:
            return iam.FederatedPrincipal(
                provider.open_id_connect_provider_arn,
                conditions={
                    "StringEquals": {f"{GITHUB_OIDC}:aud": "sts.amazonaws.com"},
                    "StringLike": {f"{GITHUB_OIDC}:sub": subject},
                },
                assume_role_action="sts:AssumeRoleWithWebIdentity",
            )

        # lista de todo lo que aws puede hacer, github solo puede asumir estos en específico
        bootstrap_arns = [
            self.format_arn(
                service="iam", region="", account=self.account,
                resource="role",
                resource_name=(
                    f"cdk-{BOOTSTRAP_QUALIFIER}-{role}-role-"
                    f"{self.account}-{self.region}"
                ),
            )
            for role in BOOTSTRAP_ROLES
        ]

        # -- Github Actions lo tomaŕa para ejecutar cdk diff (validar cambios exactos)
        self.plan_role = iam.Role(
            self, "PlanRole",
            role_name="github-ci-plan",
            description=f"GitHub Actions: {GITHUB_SUBJECT}:pull_request",
            assumed_by=_trust(f"{GITHUB_SUBJECT}:pull_request"),
        )

        # le indico que va a usar los roles de la lista de bootstrap_arns
        self.plan_role.add_to_policy(iam.PolicyStatement(
            sid="AssumeCdkBootstrapRoles",
            actions=["sts:AssumeRole"],
            resources=bootstrap_arns,
        ))

        # -- Un rol por imagen: cada uno solo publica en su repositorio.
        # Los workflows pasan AWS_TRAIN_ROLE_ARN y AWS_SERVE_ROLE_ARN, distintos.
        def _image_role(construct_id: str, name: str, repository: str) -> iam.Role:
            role = iam.Role(
                self, construct_id,
                role_name=name,
                description=f"GitHub Actions: publica pinguinos/{repository}",
                assumed_by=_trust(f"{GITHUB_SUBJECT}:ref:refs/heads/main"),
            )
            # Llave de acceso temporal
            role.add_to_policy(iam.PolicyStatement(
                sid="EcrAuthToken",
                actions=["ecr:GetAuthorizationToken"],
                resources=["*"],
            ))
            # Subida de capas e imagen, solo en este repositorio
            role.add_to_policy(iam.PolicyStatement(
                sid="PushImage",
                actions=list(PUSH_ACTIONS),
                resources=[
                    f"arn:aws:ecr:{self.region}:{self.account}"
                    f":repository/pinguinos/{repository}",
                ],
            ))
            return role

        self.train_role = _image_role("TrainRole", "github-ci-train", "train")
        self.serve_role = _image_role("ServeRole", "github-ci-serve", "serve")

        CfnOutput(self, "PlanRoleArn", value=self.plan_role.role_arn)
        CfnOutput(self, "TrainRoleArn", value=self.train_role.role_arn)
        CfnOutput(self, "ServeRoleArn", value=self.serve_role.role_arn)

        Tags.of(self).add("project", "pinguinos")
        Tags.of(self).add("env", "dev")
        Tags.of(self).add("owner", "jair")