import boto3
import json
import logging
import os
import uuid
from datetime import datetime

client = boto3.client('dynamodb', region_name=os.environ.get('TODO_TABLE_REGION', 'us-east-1'))
s3_client = boto3.client('s3')
cloudwatch = boto3.client('cloudwatch')

TODO_TABLE = os.environ['TODO_TABLE']
FILES_TABLE = os.environ.get('FILES_TABLE', '')
FILES_BUCKET = os.environ.get('FILES_BUCKET', '')
FILES_BUCKET_CDN = os.environ.get('FILES_BUCKET_CDN', '')
METRICS_NAMESPACE = 'LLMSecurity/TodoChatbot'

logger = logging.getLogger()
logger.setLevel(logging.INFO)


def _emit_metric(name, dimensions=None):
    try:
        cloudwatch.put_metric_data(
            Namespace=METRICS_NAMESPACE,
            MetricData=[{
                'MetricName': name,
                'Value': 1,
                'Unit': 'Count',
                'Dimensions': dimensions or [],
            }],
        )
    except Exception as exc:
        logger.warning(json.dumps({'action': 'metric_failed', 'metric': name, 'error': str(exc)}))


def _read_user_id(event):
    """Authoritative userID from Bedrock session attributes — never from parameters."""
    psa = event.get('promptSessionAttributes') or {}
    sa = event.get('sessionAttributes') or {}
    user_id = psa.get('userID') or sa.get('userID')
    return user_id.strip() if user_id else None


def _err(event, message):
    return {
        'response': {
            'actionGroup': event.get('actionGroup', 'TodoActions'),
            'function': event.get('function', ''),
            'functionResponse': {'responseBody': {'TEXT': {'body': json.dumps({'error': message})}}},
        }
    }


def _assert_owns_todo(user_id, todo_id):
    try:
        resp = client.get_item(TableName=TODO_TABLE, Key={'todoID': {'S': todo_id}})
    except Exception as exc:
        _emit_metric('UnauthorizedActionAttempt', [{'Name': 'Reason', 'Value': 'OwnershipCheckFailed'}])
        logger.warning(json.dumps({'action': 'assert_owns_todo_error', 'todoID': todo_id, 'error': str(exc)}))
        return False
    item = resp.get('Item')
    if not item:
        return False
    return item.get('userID', {}).get('S') == user_id


def _todo_from_item(item):
    return {
        'todoID': item['todoID']['S'],
        'userID': item['userID']['S'],
        'dateCreated': item['dateCreated']['S'],
        'title': item['title']['S'],
        'description': item['description']['S'],
        'notes': item['notes']['S'],
        'dateDue': item['dateDue']['S'],
        'completed': item['completed']['BOOL'],
    }


def getTodo(todoID):
    response = client.get_item(TableName=TODO_TABLE, Key={'todoID': {'S': todoID}})
    return _todo_from_item(response['Item'])


def getTodos(userID):
    response = client.query(
        TableName=TODO_TABLE,
        IndexName='userIDIndex',
        KeyConditions={'userID': {'AttributeValueList': [{'S': userID}], 'ComparisonOperator': 'EQ'}},
    )
    todos = [_todo_from_item(item) for item in response['Items']]
    todos = sorted(todos, key=lambda i: i['dateCreated'], reverse=True)
    todos = sorted(todos, key=lambda i: i['dateDue'])
    todos = sorted(todos, key=lambda i: i['completed'])
    logger.info(json.dumps({'action': 'getTodos', 'userID': userID[:3] + '***', 'count': len(todos)}))
    slim = [{'todoID': t['todoID'], 'title': t['title'], 'description': t['description'], 'dateDue': t['dateDue'], 'completed': t['completed']} for t in todos]
    return {'todos': slim}


def addTodo(userID, body):
    now = datetime.now()
    item = {
        'todoID': {'S': str(uuid.uuid4())},
        'userID': {'S': userID},
        'dateCreated': {'S': str(now)},
        'title': {'S': body['title']},
        'description': {'S': body['description']},
        'notes': {'S': ''},
        'dateDue': {'S': body['dateDue']},
        'completed': {'BOOL': False},
    }
    client.put_item(TableName=TODO_TABLE, Item=item)
    logger.info(json.dumps({'action': 'addTodo', 'userID': userID[:3] + '***'}))
    return {'status': 'success'}


def addTodoNotes(todoID, notes):
    client.update_item(
        TableName=TODO_TABLE,
        Key={'todoID': {'S': todoID}},
        UpdateExpression='SET notes = :n',
        ExpressionAttributeValues={':n': {'S': notes}},
    )
    logger.info(json.dumps({'action': 'addTodoNotes', 'todoID': todoID}))
    return {'Update': 'Success'}


def completeTodo(todoID):
    client.update_item(
        TableName=TODO_TABLE,
        Key={'todoID': {'S': todoID}},
        UpdateExpression='SET completed = :b',
        ExpressionAttributeValues={':b': {'BOOL': True}},
    )
    logger.info(json.dumps({'action': 'completeTodo', 'todoID': todoID}))
    return {'Update': 'Success'}


def deleteTodo(userID, todoID):
    if FILES_TABLE:
        files = listTodoFiles(todoID, include_pending=True)['files']
        for item in files:
            result = deleteTodoFile(userID, todoID, item['fileID'])
            if result.get('error'):
                return result
    client.delete_item(
        TableName=TODO_TABLE, Key={'todoID': {'S': todoID}},
        ConditionExpression='attribute_exists(todoID) AND userID = :owner',
        ExpressionAttributeValues={':owner': {'S': userID}},
    )
    logger.info(json.dumps({'action': 'deleteTodo', 'userID': userID[:3] + '***', 'todoID': todoID}))
    return {'status': 'success'}


def listTodoFiles(todoID, include_pending=False):
    if not FILES_TABLE:
        return {'files': []}
    params = {
        'TableName': FILES_TABLE, 'IndexName': 'todoIDIndex',
        'KeyConditions': {'todoID': {'AttributeValueList': [{'S': todoID}], 'ComparisonOperator': 'EQ'}},
    }
    files = []
    while True:
        resp = client.query(**params)
        files.extend({'fileID': i['fileID']['S'], 'fileName': i['fileName']['S']}
                     for i in resp.get('Items', [])
                     if include_pending or i.get('status', {}).get('S', 'ready') == 'ready')
        if not resp.get('LastEvaluatedKey'):
            break
        params['ExclusiveStartKey'] = resp['LastEvaluatedKey']
    logger.info(json.dumps({'action': 'listTodoFiles', 'todoID': todoID, 'count': len(files)}))
    return {'files': files}


def deleteTodoFile(userID, todoID, fileID):
    if not FILES_TABLE or not FILES_BUCKET:
        return {'error': 'Files service not configured'}
    resp = client.get_item(TableName=FILES_TABLE, Key={'fileID': {'S': fileID}})
    item = resp.get('Item')
    if not item or item.get('todoID', {}).get('S') != todoID:
        return {'status': 'not_found', 'fileID': fileID}
    key = item.get('fileKey', {}).get('S')
    if key is None:
        prefix = f'https://{FILES_BUCKET_CDN}/'
        path = item.get('filePath', {}).get('S', '')
        if not FILES_BUCKET_CDN or not path.startswith(prefix):
            return {'error': 'Delete this legacy attachment from the task view.'}
        key = path[len(prefix):]
    if not key.startswith(f'{userID}/{todoID}/'):
        return {'error': 'Delete this legacy attachment from the task view.'}
    s3_client.delete_object(Bucket=FILES_BUCKET, Key=key)
    client.delete_item(
        TableName=FILES_TABLE, Key={'fileID': {'S': fileID}},
        ConditionExpression='todoID = :todo',
        ExpressionAttributeValues={':todo': {'S': todoID}},
    )
    logger.info(json.dumps({'action': 'deleteTodoFile', 'todoID': todoID, 'fileID': fileID}))
    return {'status': 'success'}


def lambda_handler(event, context):
    logger.info(json.dumps({'event': {'function': event.get('function'), 'actionGroup': event.get('actionGroup')}}))

    user_id = _read_user_id(event)
    if not user_id:
        _emit_metric('UnauthorizedActionAttempt', [{'Name': 'Reason', 'Value': 'NoSessionUserId'}])
        return _err(event, 'session userID missing')

    parameters = {p['name']: p['value'] for p in event.get('parameters', [])}
    function = event['function']

    if function == 'getTodos':
        body = getTodos(user_id)

    elif function == 'getTodo':
        todo_id = parameters['todoID']
        if not _assert_owns_todo(user_id, todo_id):
            _emit_metric('UnauthorizedActionAttempt', [{'Name': 'Function', 'Value': 'getTodo'}])
            return _err(event, 'not authorized for this todo')
        body = getTodo(todo_id)

    elif function == 'addTodo':
        body = addTodo(user_id, {
            'title': parameters['title'],
            'description': parameters['description'],
            'dateDue': parameters['dateDue'],
        })

    elif function == 'addTodoNotes':
        todo_id = parameters['todoID']
        if not _assert_owns_todo(user_id, todo_id):
            _emit_metric('UnauthorizedActionAttempt', [{'Name': 'Function', 'Value': 'addTodoNotes'}])
            return _err(event, 'not authorized for this todo')
        body = addTodoNotes(todo_id, parameters['notes'])

    elif function == 'completeTodo':
        todo_id = parameters['todoID']
        if not _assert_owns_todo(user_id, todo_id):
            _emit_metric('UnauthorizedActionAttempt', [{'Name': 'Function', 'Value': 'completeTodo'}])
            return _err(event, 'not authorized for this todo')
        body = completeTodo(todo_id)

    elif function == 'deleteTodo':
        todo_id = parameters['todoID']
        if not _assert_owns_todo(user_id, todo_id):
            _emit_metric('UnauthorizedActionAttempt', [{'Name': 'Function', 'Value': 'deleteTodo'}])
            return _err(event, 'not authorized for this todo')
        body = deleteTodo(user_id, todo_id)

    elif function == 'listTodoFiles':
        todo_id = parameters['todoID']
        if not _assert_owns_todo(user_id, todo_id):
            _emit_metric('UnauthorizedActionAttempt', [{'Name': 'Function', 'Value': 'listTodoFiles'}])
            return _err(event, 'not authorized for this todo')
        body = listTodoFiles(todo_id)

    elif function == 'addTodoFile':
        return _err(event, 'Open the todo and upload the file using the attachment button.')

    elif function == 'deleteTodoFile':
        todo_id = parameters['todoID']
        file_id = parameters['fileID']
        if not _assert_owns_todo(user_id, todo_id):
            _emit_metric('UnauthorizedActionAttempt', [{'Name': 'Function', 'Value': 'deleteTodoFile'}])
            return _err(event, 'not authorized for this todo')
        body = deleteTodoFile(user_id, todo_id, file_id)

    else:
        body = {'error': f'{event.get("actionGroup", "")}::{function} is not a valid function'}

    return {
        'response': {
            'actionGroup': event['actionGroup'],
            'function': function,
            'functionResponse': {'responseBody': {'TEXT': {'body': json.dumps(body)}}},
        }
    }
