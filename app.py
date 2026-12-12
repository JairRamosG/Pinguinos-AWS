#!/usr/bin/env python3
import os

import aws_cdk as cdk

from pinguinos.pinguinos_stack import PinguinosStack
from pinguinos.serve_stack import PinguinosServeStack


app = cdk.App()

env=cdk.Environment(
        account=os.getenv('CDK_DEFAULT_ACCOUNT'),
        region=os.getenv('CDK_DEFAULT_REGION')
        )

image_tag = app.node.try_get_context("image_tag") or os.getenv('PENGUINS_TAG') or "unknown"

alarm_email = app.node.try_get_context("alarm_email") or ""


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

app.synth()
