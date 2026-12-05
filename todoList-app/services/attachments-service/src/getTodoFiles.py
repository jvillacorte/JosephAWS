import os

from file_auth import dynamo, log_request, not_found, owns_todo, respond


def lambda_handler(event, context):
    log_request(event)
    if not owns_todo(event):
        return not_found()
    params = {
        'TableName': os.environ['TODOFILES_TABLE'],
        'IndexName': 'todoIDIndex',
        'KeyConditionExpression': 'todoID = :todo',
        'ExpressionAttributeValues': {':todo': {'S': event['pathParameters']['todoID']}},
    }
    files = []
    while True:
        result = dynamo.query(**params)
        for item in result.get('Items', []):
            if item.get('status', {}).get('S', 'ready') == 'ready':
                files.append({
                    'fileID': item['fileID']['S'],
                    'todoID': item['todoID']['S'],
                    'fileName': item['fileName']['S'],
                })
        if not result.get('LastEvaluatedKey'):
            break
        params['ExclusiveStartKey'] = result['LastEvaluatedKey']
    return respond(200, {'files': files})
