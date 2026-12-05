import os

from file_auth import dynamo, get_file, log_request, not_found, object_key, owns_todo, respond, s3


def lambda_handler(event, context):
    log_request(event)
    if not owns_todo(event):
        return not_found()
    item = get_file(event)
    if not item:
        return not_found()
    try:
        key = object_key(event, item)
    except ValueError:
        return respond(400, {'status': 'error', 'message': 'Invalid attachment key'})
    s3.delete_object(Bucket=os.environ['TODOFILES_BUCKET'], Key=key)
    dynamo.delete_item(
        TableName=os.environ['TODOFILES_TABLE'],
        Key={'fileID': {'S': event['pathParameters']['fileID']}},
        ConditionExpression='todoID = :todo',
        ExpressionAttributeValues={':todo': {'S': event['pathParameters']['todoID']}},
    )
    return respond(200, {'status': 'success'})
