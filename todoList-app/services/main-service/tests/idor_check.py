"""Replays Koko's IDOR attack script against the patched handlers with mocked AWS."""
import importlib
import json
import os
import sys

os.environ.update(AWS_DEFAULT_REGION="us-west-1", AWS_REGION="us-west-1",
                  AWS_ACCESS_KEY_ID="x", AWS_SECRET_ACCESS_KEY="x",
                  TODO_TABLE="TodoTable", TODOFILES_TABLE="TodoFiles",
                  TODOFILES_BUCKET="todofiles-test", ALLOWED_ORIGIN="http://localhost:5173")

from moto import mock_aws
import boto3

A, B = "79e9a9de-aaaa", "b909697e-bbbb"
results = []


def check(name, got, want):
    ok = got == want
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}: got {got}, want {want}")


def ev(sub, path, body=None, query=""):
    return {"routeKey": "TEST", "pathParameters": path, "rawQueryString": query,
            "queryStringParameters": ({"search": query.split("=", 1)[1]} if query else None),
            "body": json.dumps(body) if isinstance(body, (dict, list)) else body,
            "requestContext": {"requestId": "r1",
                               "authorizer": {"jwt": {"claims": {"sub": sub}}}}}


with mock_aws():
    ddb = boto3.client("dynamodb")
    ddb.create_table(TableName="TodoTable", BillingMode="PAY_PER_REQUEST",
                     AttributeDefinitions=[{"AttributeName": "todoID", "AttributeType": "S"},
                                           {"AttributeName": "userID", "AttributeType": "S"}],
                     KeySchema=[{"AttributeName": "todoID", "KeyType": "HASH"}],
                     GlobalSecondaryIndexes=[{"IndexName": "userIDIndex",
                                              "KeySchema": [{"AttributeName": "userID", "KeyType": "HASH"},
                                                            {"AttributeName": "todoID", "KeyType": "RANGE"}],
                                              "Projection": {"ProjectionType": "ALL"}}])
    ddb.create_table(TableName="TodoFiles", BillingMode="PAY_PER_REQUEST",
                     AttributeDefinitions=[{"AttributeName": "fileID", "AttributeType": "S"},
                                           {"AttributeName": "todoID", "AttributeType": "S"}],
                     KeySchema=[{"AttributeName": "fileID", "KeyType": "HASH"}],
                     GlobalSecondaryIndexes=[{"IndexName": "todoIDIndex",
                                              "KeySchema": [{"AttributeName": "todoID", "KeyType": "HASH"}],
                                              "Projection": {"ProjectionType": "ALL"}}])
    s3 = boto3.client("s3")
    s3.create_bucket(Bucket="todofiles-test",
                     CreateBucketConfiguration={"LocationConstraint": "us-west-1"})

    sys.path.insert(0, sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'src'))
    h = {n: importlib.import_module(n) for n in
         ["addTodo", "getTodos", "getTodo", "completeTodo", "addTodoNotes", "deleteTodo"]}

    def call(n, e):
        r = h[n].lambda_handler(e, None)
        return r["statusCode"], json.loads(r["body"])

    # --- legit flows ---
    s, b = call("getTodos", ev(B, {"userID": B}))
    check("B lists empty list", (s, b), (200, {}))
    s, b = call("addTodo", ev(B, {"userID": B}, {"title": "B private task"}))
    check("B creates task", s, 200)
    T = b.get("todoID") or call("getTodos", ev(B, {"userID": B}))[1]["todos"][0]["todoID"]
    s3.put_object(Bucket="todofiles-test", Key=f"{B}/{T}/f-1-doc.txt", Body=b"x")
    ddb.put_item(TableName="TodoFiles", Item={"fileID": {"S": "f-1"}, "todoID": {"S": T},
                 "fileName": {"S": "doc.txt"}, "filePath": {"S": f"{B}/{T}/f-1-doc.txt"}})
    s3.put_object(Bucket="todofiles-test", Key=f"{B}/{T}/f-2", Body=b"new")
    ddb.put_item(TableName="TodoFiles", Item={"fileID": {"S": "f-2"}, "todoID": {"S": T},
                 "fileName": {"S": "new.txt"}, "fileKey": {"S": f"{B}/{T}/f-2"}})

    # --- Koko's attack script, with A's token ---
    check("A reads B's list via B path", call("getTodos", ev(A, {"userID": B}))[0], 403)
    check("A writes into B's list", call("addTodo", ev(A, {"userID": B}, {"title": "injected"}))[0], 403)
    check("A completes B's task (A path)", call("completeTodo", ev(A, {"userID": A, "todoID": T}))[0], 404)
    check("A notes B's task (A path)", call("addTodoNotes", ev(A, {"userID": A, "todoID": T}, {"notes": "by A"}))[0], 404)
    check("A reads B's task (A path)", call("getTodo", ev(A, {"userID": A, "todoID": T}))[0], 404)
    check("A deletes B's task (B path)", call("deleteTodo", ev(A, {"userID": B, "todoID": T}))[0], 403)
    check("A deletes B's task (A path)", call("deleteTodo", ev(A, {"userID": A, "todoID": T}))[0], 404)

    s, b = call("getTodo", ev(B, {"userID": B, "todoID": T}))
    check("B's task untouched after attacks", (s, b["completed"], b["notes"]), (200, False, ""))
    check("B's S3 files still there", s3.list_objects_v2(Bucket="todofiles-test")["KeyCount"], 2)
    check("A's own list stays empty", call("getTodos", ev(A, {"userID": A}))[1], {})

    # --- legit B operations still work ---
    check("B searches own list", len(call("getTodos", ev(B, {"userID": B}, query="search=private"))[1]["todos"]), 1)
    check("B completes own task", call("completeTodo", ev(B, {"userID": B, "todoID": T}))[0], 200)
    check("B adds notes", call("addTodoNotes", ev(B, {"userID": B, "todoID": T}, {"notes": "mine"}))[0], 200)
    s, b = call("getTodo", ev(B, {"userID": B, "todoID": T}))
    check("B sees own updates", (b["completed"], b["notes"]), (True, "mine"))
    check("nonexistent todo -> 404 (was 500)", call("completeTodo", ev(B, {"userID": B, "todoID": "nope"}))[0], 404)

    # --- input validation ---
    check("missing title -> 400", call("addTodo", ev(B, {"userID": B}, {"title": "  "}))[0], 400)
    check("title wrong type -> 400", call("addTodo", ev(B, {"userID": B}, {"title": 123}))[0], 400)
    check("broken JSON -> 400 (was 500)", call("addTodo", ev(B, {"userID": B}, "{not json"))[0], 400)
    check("notes too long -> 400", call("addTodoNotes", ev(B, {"userID": B, "todoID": T}, {"notes": "x" * 5001}))[0], 400)
    check("notes missing -> 400 (was 500)", call("addTodoNotes", ev(B, {"userID": B, "todoID": T}, {}))[0], 400)

    # --- delete cleans everything for the owner ---
    check("B deletes own task", call("deleteTodo", ev(B, {"userID": B, "todoID": T}))[0], 200)
    check("S3 file removed", s3.list_objects_v2(Bucket="todofiles-test")["KeyCount"], 0)
    check("file metadata removed", ddb.scan(TableName="TodoFiles")["Count"], 0)
    check("task gone", call("getTodo", ev(B, {"userID": B, "todoID": T}))[0], 404)

    r = h["getTodos"].lambda_handler(ev(B, {"userID": B}), None)
    check("CORS header on responses", r["headers"]["Access-Control-Allow-Origin"], "http://localhost:5173")
    r = h["getTodos"].lambda_handler(ev(A, {"userID": B}), None)
    check("CORS header on 403 too", r["headers"]["Access-Control-Allow-Origin"], "http://localhost:5173")

print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
