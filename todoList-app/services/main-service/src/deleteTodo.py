import boto3
import os
import logging

from auth import caller_id, path_user_ok, forbidden, not_found, log_request, respond

dynamo = boto3.client('dynamodb', region_name=os.environ.get('AWS_REGION', 'us-east-1'))
s3 = boto3.resource('s3')
logger = logging.getLogger()
logger.setLevel(logging.INFO)

bucket = s3.Bucket(os.environ['TODOFILES_BUCKET'])

def deleteTodo(todoID, userID):
    # Atomic ownership check: only deletes if the todo exists AND is the caller's.
    dynamo.delete_item(
        TableName=os.environ['TODO_TABLE'],
        Key={
            'todoID': {
                'S': todoID
            }
        },
        ConditionExpression="attribute_exists(todoID) AND userID = :u",
        ExpressionAttributeValues={':u': {'S': userID}}
    )
    logger.info(f"{todoID} deleted")

def deleteTodoFilesS3(userID, todoID):
    prefix = userID + "/" + todoID + "/"
    for key in bucket.objects.filter(Prefix=prefix):
        key.delete()
    return (f"{todoID} files deleted from s3")

def deleteTodoFilesDynamo(todoID):
    params = {
        'TableName': os.environ['TODOFILES_TABLE'],
        'IndexName': 'todoIDIndex',
        'KeyConditionExpression': 'todoID = :todo',
        'ExpressionAttributeValues': {':todo': {'S': todoID}},
    }
    while True:
        response = dynamo.query(**params)
        for item in response.get('Items', []):
            dynamo.delete_item(
                TableName=os.environ['TODOFILES_TABLE'],
                Key={'fileID': item['fileID']},
            )
        if not response.get('LastEvaluatedKey'):
            break
        params['ExclusiveStartKey'] = response['LastEvaluatedKey']


def lambda_handler(event, context):
    log_request(logger, event)
    if not path_user_ok(event):
        return forbidden()
    userID = caller_id(event)
    todoID = event["pathParameters"]["todoID"]

    # Delete the todo first, with the ownership condition. If the caller
    # doesn't own it, nothing (todo, files, S3 objects) gets touched.
    try:
        deleteTodo(todoID, userID)
    except dynamo.exceptions.ConditionalCheckFailedException:
        return not_found()

    deleteTodoFilesS3(userID, todoID)
    deleteTodoFilesDynamo(todoID)
    return respond(200, {"status": "success"}, methods='GET, DELETE, POST')
