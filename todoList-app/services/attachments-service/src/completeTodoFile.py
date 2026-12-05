import os

from botocore.exceptions import ClientError
from file_auth import dynamo, get_file, log_request, not_found, object_key, owns_todo, respond, s3


def lambda_handler(event, context):
    log_request(event)
    if not owns_todo(event):
        return not_found()
    item = get_file(event)
    if not item:
        return not_found()
    if item.get('status', {}).get('S') == 'ready':
        return respond(200, {'status': 'success'})
    if item.get('status', {}).get('S') != 'uploading':
        return not_found()
    try:
        key = object_key(event, item)
    except ValueError:
        return respond(400, {'status': 'error', 'message': 'Invalid attachment key'})
    try:
        s3.head_object(Bucket=os.environ['TODOFILES_BUCKET'], Key=key)
    except ClientError as exc:
        if exc.response['Error']['Code'] in ('404', 'NoSuchKey', 'NotFound'):
            return respond(400, {'status': 'error', 'message': 'File has not been uploaded'})
        raise
    dynamo.update_item(
        TableName=os.environ['TODOFILES_TABLE'],
        Key={'fileID': {'S': event['pathParameters']['fileID']}},
        UpdateExpression='SET #status = :ready',
        ConditionExpression='todoID = :todo AND #status = :uploading',
        ExpressionAttributeNames={'#status': 'status'},
        ExpressionAttributeValues={
            ':ready': {'S': 'ready'}, ':uploading': {'S': 'uploading'},
            ':todo': {'S': event['pathParameters']['todoID']},
        },
    )
    return respond(200, {'status': 'success'})
