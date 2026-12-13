#!/usr/bin/env python3
import os

import aws_cdk as cdk

from pinguinos.pinguinos_stack import PinguinosStack
from pinguinos.serve_stack import PinguinosServeStack
from pinguinos.ci_stack import GithubOidcStack


app = cdk.App()

env=cdk.Environment(
        account=os.getenv('CDK_DEFAULT_ACCOUNT'),
        region=os.getenv('CDK_DEFAULT_REGION')
        )

image_tag = app.node.try_get_context("image_tag") or os.getenv('PENGUINS_TAG') or "unknown"

# Sin email las alarmas existen pero no notifican; el stack avisa. El entorno
# permite exportarlo una vez y que todos los deploys lo mantengan (incluido
# run-training.sh, que sin esto borraria la suscripcion).
alarm_email = (
    app.node.try_get_context("alarm_email")
    or os.getenv("PENGUINS_ALARM_EMAIL")
    or ""
)


pinguinos = PinguinosStack(
    app, "PinguinosStack",
    env=env,
    image_tag=image_tag,
    alarm_email=alarm_email,
)

PinguinosServeStack(
    app, "PinguinosServeStack",
    env=env,
    vpc=pinguinos.dev_vpc,
    bucket_name=pinguinos.bucket.bucket_name,
    image_tag=image_tag,
    model_run=app.node.try_get_context("model_run") or "",
    allowed_ip=app.node.try_get_context("allowed_ip") or "",
    alarm_topic=pinguinos.alarm_topic,
)

GithubOidcStack(
    app, "GithubOidcStack",
    env=env
)

"""
STACK=GithubOidcStack
gh variable set AWS_ACCOUNT_ID --body "$(AWS_PROFILE=mi-asus aws sts get-caller-identity --query Account --output text)"
gh variable set AWS_PLAN_ROLE_ARN --body "$(AWS_PROFILE=mi-asus aws cloudformation describe-stacks --stack-name "$STACK" --query "Stacks[0].Outputs[?OutputKey=='PlanRoleArn'].OutputValue" --output text)"
gh variable set AWS_TRAIN_ROLE_ARN --body "$(AWS_PROFILE=mi-asus aws cloudformation describe-stacks --stack-name "$STACK" --query "Stacks[0].Outputs[?OutputKey=='TrainRoleArn'].OutputValue" --output text)"
gh variable set AWS_SERVE_ROLE_ARN --body "$(AWS_PROFILE=mi-asus aws cloudformation describe-stacks --stack-name "$STACK" --query "Stacks[0].Outputs[?OutputKey=='ServeRoleArn'].OutputValue" --output text)"
gh variable set ALLOWED_IP  --body "$(curl -fsS https://checkip.amazonaws.com)/32"
gh variable set ALARM_EMAIL --body "tu-correo@ejemplo.com"
"""

app.synth()
