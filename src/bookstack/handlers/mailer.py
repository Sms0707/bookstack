"""Runs OUTSIDE the VPC: reads a notification object from S3 and emails it with SES."""
import json
import os
from urllib.parse import unquote_plus

import boto3

s3 = boto3.client("s3")
ses = boto3.client("sesv2")


def handler(event, context):
    for record in event["Records"]:
        bucket = record["s3"]["bucket"]["name"]
        key = unquote_plus(record["s3"]["object"]["key"])
        note = json.loads(s3.get_object(Bucket=bucket, Key=key)["Body"].read())
        sender = os.environ.get("SENDER_EMAIL")
        if not sender:
            print(f"Email disabled; skipped {key}")
            continue
        ses.send_email(
            FromEmailAddress=sender,
            Destination={"ToAddresses": [note["to"]]},
            Content={"Simple": {"Subject": {"Data": note["subject"]},
                                "Body": {"Text": {"Data": note["body"]}}}},
        )
