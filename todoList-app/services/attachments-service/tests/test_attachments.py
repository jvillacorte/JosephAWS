import importlib
import json
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

os.environ.update(
    AWS_DEFAULT_REGION='us-east-1', TODO_TABLE='todos', TODOFILES_TABLE='files',
    TODOFILES_BUCKET='bucket', TODOFILES_BUCKET_CDN='cdn.example',
)
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

ddb = MagicMock()
s3 = MagicMock()
with patch('boto3.client', side_effect=lambda service, **kwargs: ddb if service == 'dynamodb' else s3):
    auth = importlib.import_module('file_auth')
    upload = importlib.import_module('addTodoFiles')
    complete = importlib.import_module('completeTodoFile')
    listing = importlib.import_module('getTodoFiles')
    download = importlib.import_module('getTodoFile')
    delete = importlib.import_module('deleteTodoFile')


def event(user='owner', todo='t1', file_id='f1', body=None, email=None):
    claims = {'sub': user}
    if email:
        claims.update(email=email, email_verified='true')
    return {
        'pathParameters': {'todoID': todo, 'fileID': file_id},
        'body': json.dumps(body) if body is not None else None,
        'requestContext': {'authorizer': {'jwt': {'claims': claims}}},
    }


def todo(owner='owner'):
    return {'Item': {'userID': {'S': owner}}}


def file_item(key='owner/t1/f1', status='ready'):
    return {'Item': {
        'fileID': {'S': 'f1'}, 'todoID': {'S': 't1'},
        'fileName': {'S': 'test#?.txt'}, 'fileKey': {'S': key},
        'status': {'S': status},
    }}


class AttachmentTests(unittest.TestCase):
    def setUp(self):
        ddb.reset_mock(return_value=True, side_effect=True)
        s3.reset_mock(return_value=True, side_effect=True)
        s3.generate_presigned_url.return_value = 'https://signed.example'

    def test_upload_reserves_server_generated_key_and_signs_put(self):
        ddb.get_item.return_value = todo()
        response = upload.lambda_handler(event(body={'fileName': 'a#?.txt'}), None)
        self.assertEqual(response['statusCode'], 201)
        record = ddb.put_item.call_args.kwargs['Item']
        self.assertTrue(record['fileKey']['S'].startswith('owner/t1/'))
        self.assertEqual(record['fileName']['S'], 'a#?.txt')
        self.assertEqual(record['status']['S'], 'uploading')
        self.assertEqual(s3.generate_presigned_url.call_args.args[0], 'put_object')

    def test_other_user_cannot_upload_list_or_access_files(self):
        for handler in (upload, listing, complete, download, delete):
            with self.subTest(handler=handler.__name__):
                ddb.reset_mock(return_value=True, side_effect=True)
                s3.reset_mock(return_value=True, side_effect=True)
                ddb.get_item.return_value = todo('other')
                self.assertEqual(handler.lambda_handler(event(body={'fileName': 'x'}), None)['statusCode'], 404)
                ddb.put_item.assert_not_called()
                s3.generate_presigned_url.assert_not_called()
                s3.delete_object.assert_not_called()

    def test_complete_checks_object_before_marking_ready(self):
        ddb.get_item.side_effect = [todo(), file_item(status='uploading')]
        response = complete.lambda_handler(event(), None)
        self.assertEqual(response['statusCode'], 200)
        s3.head_object.assert_called_once_with(Bucket='bucket', Key='owner/t1/f1')
        ddb.update_item.assert_called_once()

    def test_complete_can_be_retried_after_a_lost_response(self):
        ddb.get_item.side_effect = [todo(), file_item()]
        self.assertEqual(complete.lambda_handler(event(), None)['statusCode'], 200)
        ddb.update_item.assert_not_called()
        s3.head_object.assert_not_called()

    def test_list_hides_pending_items_and_reads_all_pages(self):
        ddb.get_item.return_value = todo()
        ready = file_item()['Item']
        pending = file_item('owner/t1/f2', 'uploading')['Item']
        ddb.query.side_effect = [
            {'Items': [pending], 'LastEvaluatedKey': {'fileID': {'S': 'f2'}}},
            {'Items': [ready]},
        ]
        result = json.loads(listing.lambda_handler(event(), None)['body'])
        self.assertEqual(result['files'], [{'fileID': 'f1', 'todoID': 't1', 'fileName': 'test#?.txt'}])
        self.assertEqual(ddb.query.call_count, 2)

    def test_download_preserves_exact_legacy_key(self):
        legacy = file_item()['Item']
        del legacy['fileKey']
        legacy['filePath'] = {'S': 'https://cdn.example/owner@example.com/t1/report#%20?.txt'}
        ddb.get_item.side_effect = [todo(), {'Item': legacy}]
        response = download.lambda_handler(event(email='owner@example.com'), None)
        self.assertEqual(response['statusCode'], 200)
        self.assertEqual(s3.generate_presigned_url.call_args.kwargs['Params']['Key'],
                         'owner@example.com/t1/report#%20?.txt')

    def test_file_from_different_todo_is_not_deleted(self):
        other = file_item()['Item']
        other['todoID'] = {'S': 't2'}
        ddb.get_item.side_effect = [todo(), {'Item': other}]
        self.assertEqual(delete.lambda_handler(event(), None)['statusCode'], 404)
        s3.delete_object.assert_not_called()
        ddb.delete_item.assert_not_called()

    def test_forged_object_key_is_not_signed_or_deleted(self):
        for handler in (download, delete):
            with self.subTest(handler=handler.__name__):
                ddb.reset_mock(return_value=True, side_effect=True)
                s3.reset_mock(return_value=True, side_effect=True)
                ddb.get_item.side_effect = [todo(), file_item(key='victim/t1/file')]
                self.assertEqual(handler.lambda_handler(event(), None)['statusCode'], 400)
                s3.generate_presigned_url.assert_not_called()
                s3.delete_object.assert_not_called()

    def test_delete_uses_stored_key_not_request_body(self):
        ddb.get_item.side_effect = [todo(), file_item()]
        response = delete.lambda_handler(event(body={'filePath': 'victim/file'}), None)
        self.assertEqual(response['statusCode'], 200)
        s3.delete_object.assert_called_once_with(Bucket='bucket', Key='owner/t1/f1')

    def test_upload_write_failure_does_not_report_success(self):
        ddb.get_item.return_value = todo()
        ddb.put_item.side_effect = RuntimeError('write failed')
        with self.assertRaises(RuntimeError):
            upload.lambda_handler(event(body={'fileName': 'x'}), None)
        s3.generate_presigned_url.assert_not_called()


if __name__ == '__main__':
    unittest.main()
