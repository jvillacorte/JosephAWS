import os
from urllib.parse import quote

from file_auth import get_file, log_request, not_found, object_key, owns_todo, respond, s3


def lambda_handler(event, context):
    log_request(event)
    if not owns_todo(event):
        return not_found()
    item = get_file(event)
    if not item or item.get('status', {}).get('S', 'ready') != 'ready':
        return not_found()
    try:
        key = object_key(event, item)
    except ValueError:
        return respond(400, {'status': 'error', 'message': 'Invalid attachment key'})
    url = s3.generate_presigned_url(
        'get_object',
        Params={
            'Bucket': os.environ['TODOFILES_BUCKET'],
            'Key': key,
            'ResponseContentDisposition': "inline; filename*=UTF-8''" + quote(item['fileName']['S'], safe=''),
            'ResponseCacheControl': 'private, no-store',
        },
        ExpiresIn=300,
    )
    return respond(200, {'url': url})
