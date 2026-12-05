import json
import os
import uuid

from file_auth import dynamo, log_request, not_found, owns_todo, request_identity, respond, s3


def lambda_handler(event, context):
    log_request(event)
    if not owns_todo(event):
        return not_found()
    try:
        body = json.loads(event.get('body') or '{}')
    except (ValueError, TypeError):
        return respond(400, {'status': 'error', 'message': 'Invalid JSON'})
    if not isinstance(body, dict):
        return respond(400, {'status': 'error', 'message': 'Expected a JSON object'})
    name = body.get('fileName')
    if not isinstance(name, str) or not name.strip() or len(name) > 255:
        return respond(400, {'status': 'error', 'message': 'Invalid file name'})

    user_id, _ = request_identity(event)
    todo_id = event['pathParameters']['todoID']
    file_id = str(uuid.uuid4())
    key = f'{user_id}/{todo_id}/{file_id}'
    dynamo.put_item(
        TableName=os.environ['TODOFILES_TABLE'],
        Item={
            'fileID': {'S': file_id}, 'todoID': {'S': todo_id},
            'fileName': {'S': name}, 'fileKey': {'S': key},
            'status': {'S': 'uploading'},
        },
        ConditionExpression='attribute_not_exists(fileID)',
    )
    url = s3.generate_presigned_url(
        'put_object', Params={'Bucket': os.environ['TODOFILES_BUCKET'], 'Key': key},
        ExpiresIn=300,
    )
    return respond(201, {'fileID': file_id, 'uploadUrl': url})
