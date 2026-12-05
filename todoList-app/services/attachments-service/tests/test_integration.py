import importlib
import json
import os
import sys
import unittest
from unittest.mock import patch

import boto3
import requests
from moto import mock_aws

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))


def event(user='owner', file_id=None, body=None):
    return {
        'pathParameters': {'todoID': 't1', 'fileID': file_id},
        'body': json.dumps(body) if body is not None else None,
        'requestContext': {'authorizer': {'jwt': {'claims': {'sub': user}}}},
    }


class AttachmentFlowTest(unittest.TestCase):
    def test_upload_download_delete_and_cross_user_denial(self):
        env = {
            'AWS_DEFAULT_REGION': 'us-east-1', 'AWS_ACCESS_KEY_ID': 'test', 'AWS_SECRET_ACCESS_KEY': 'test',
            'TODO_TABLE': 'todos', 'TODOFILES_TABLE': 'files', 'TODOFILES_BUCKET': 'attachment-test-bucket',
            'TODOFILES_BUCKET_CDN': 'cdn.example',
        }
        with patch.dict(os.environ, env), mock_aws():
            dynamo = boto3.client('dynamodb')
            s3 = boto3.client('s3')
            s3.create_bucket(Bucket='attachment-test-bucket')
            dynamo.create_table(
                TableName='todos', BillingMode='PAY_PER_REQUEST',
                AttributeDefinitions=[{'AttributeName': 'todoID', 'AttributeType': 'S'}],
                KeySchema=[{'AttributeName': 'todoID', 'KeyType': 'HASH'}],
            )
            dynamo.create_table(
                TableName='files', BillingMode='PAY_PER_REQUEST',
                AttributeDefinitions=[
                    {'AttributeName': 'fileID', 'AttributeType': 'S'},
                    {'AttributeName': 'todoID', 'AttributeType': 'S'},
                ],
                KeySchema=[{'AttributeName': 'fileID', 'KeyType': 'HASH'}],
                GlobalSecondaryIndexes=[{
                    'IndexName': 'todoIDIndex',
                    'KeySchema': [{'AttributeName': 'todoID', 'KeyType': 'HASH'}],
                    'Projection': {'ProjectionType': 'ALL'},
                }],
            )
            dynamo.put_item(TableName='todos', Item={'todoID': {'S': 't1'}, 'userID': {'S': 'owner'}})
            upload = importlib.import_module('addTodoFiles')
            complete = importlib.import_module('completeTodoFile')
            listing = importlib.import_module('getTodoFiles')
            download = importlib.import_module('getTodoFile')
            delete = importlib.import_module('deleteTodoFile')
            auth = importlib.import_module('file_auth')
            for module, attribute, value in (
                (auth, 'dynamo', dynamo), (upload, 'dynamo', dynamo), (upload, 's3', s3),
                (complete, 'dynamo', dynamo), (complete, 's3', s3),
                (listing, 'dynamo', dynamo), (download, 's3', s3),
                (delete, 'dynamo', dynamo), (delete, 's3', s3),
            ):
                replacement = patch.object(module, attribute, value)
                replacement.start()
                self.addCleanup(replacement.stop)

            reservation = upload.lambda_handler(event(body={'fileName': 'report#%20?.txt'}), None)
            self.assertEqual(reservation['statusCode'], 201)
            data = json.loads(reservation['body'])
            self.assertEqual(requests.put(data['uploadUrl'], data=b'test content', timeout=5).status_code, 200)
            file_event = event(file_id=data['fileID'])
            self.assertEqual(complete.lambda_handler(file_event, None)['statusCode'], 200)
            files = json.loads(listing.lambda_handler(event(), None)['body'])['files']
            self.assertEqual([f['fileName'] for f in files], ['report#%20?.txt'])
            url = json.loads(download.lambda_handler(file_event, None)['body'])['url']
            response = requests.get(url, timeout=5)
            self.assertEqual((response.status_code, response.content), (200, b'test content'))
            self.assertEqual(download.lambda_handler(event(user='other', file_id=data['fileID']), None)['statusCode'], 404)
            self.assertEqual(delete.lambda_handler(event(user='other', file_id=data['fileID']), None)['statusCode'], 404)
            self.assertEqual(delete.lambda_handler(file_event, None)['statusCode'], 200)
            self.assertEqual(listing.lambda_handler(event(), None)['body'], '{"files": []}')
            self.assertEqual(s3.list_objects_v2(Bucket='attachment-test-bucket')['KeyCount'], 0)


if __name__ == '__main__':
    unittest.main()
