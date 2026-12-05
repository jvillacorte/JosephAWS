import json
import logging
import os

import boto3
from botocore.config import Config

dynamo = boto3.client('dynamodb')
s3 = boto3.client('s3', config=Config(signature_version='s3v4'))
logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)


def respond(status, body):
    return {
        'statusCode': status,
        'headers': {
            'Access-Control-Allow-Origin': os.environ.get('ALLOWED_ORIGIN', '*'),
            'Access-Control-Allow-Headers': 'Content-Type,Authorization',
            'Access-Control-Allow-Methods': 'GET,POST,DELETE',
            'Cache-Control': 'no-store',
            'Content-Type': 'application/json',
        },
        'body': json.dumps(body),
    }


def request_identity(event):
    claims = event['requestContext']['authorizer']['jwt']['claims']
    return claims['sub'], claims.get('email') if str(claims.get('email_verified')).lower() == 'true' else None


def owns_todo(event):
    user_id, _ = request_identity(event)
    todo_id = event['pathParameters']['todoID']
    item = dynamo.get_item(
        TableName=os.environ['TODO_TABLE'],
        Key={'todoID': {'S': todo_id}},
        ConsistentRead=True,
    ).get('Item')
    return bool(item and item.get('userID', {}).get('S') == user_id)


def get_file(event):
    todo_id = event['pathParameters']['todoID']
    file_id = event['pathParameters']['fileID']
    item = dynamo.get_item(
        TableName=os.environ['TODOFILES_TABLE'],
        Key={'fileID': {'S': file_id}},
        ConsistentRead=True,
    ).get('Item')
    if not item or item.get('todoID', {}).get('S') != todo_id:
        return None
    return item


def object_key(event, item):
    user_id, email = request_identity(event)
    todo_id = event['pathParameters']['todoID']
    key = item.get('fileKey', {}).get('S')
    if key is None:
        # Older records stored a raw CloudFront URL rather than an S3 key.
        path = item.get('filePath', {}).get('S', '')
        prefix = f"https://{os.environ['TODOFILES_BUCKET_CDN']}/"
        if not path.startswith(prefix):
            raise ValueError('Unsupported attachment path')
        key = path[len(prefix):]
    allowed = [f'{user_id}/{todo_id}/']
    if email:
        allowed.append(f'{email}/{todo_id}/')
    if not any(key.startswith(prefix) for prefix in allowed):
        raise ValueError('Attachment key does not belong to this task')
    return key


def not_found():
    return respond(404, {'status': 'error', 'message': 'Attachment or task not found'})


def log_request(event):
    logger.info('route=%s requestId=%s', event.get('routeKey'),
                (event.get('requestContext') or {}).get('requestId'))
