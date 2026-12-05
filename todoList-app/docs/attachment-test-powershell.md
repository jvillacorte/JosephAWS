# Isolated attachment test in an existing AWS account

This creates separate main and attachment stacks and runs the website locally.
It does not deploy the assistant. AWS resources may incur charges. Use an AWS
profile authorized to create SAM resources; do not use these commands against
an existing stack.

The two templates default to the original application's resource names. **All
the parameter overrides below are required** for isolation, including on later
deployments. If a command fails, stop and investigate before continuing.

## 1. Prepare

In PowerShell, clone this branch into a new directory:

```powershell
cd $HOME
git clone --branch fix/private-attachments https://github.com/jvillacorte/JosephAWS.git CloudTask-AWS-attachment-test
cd CloudTask-AWS-attachment-test\todoList-app
```

Install AWS CLI, SAM CLI, Python 3.14, and a Node.js version supported by the
project's Vite version. Check the active AWS identity and select the intended
region:

```powershell
aws sts get-caller-identity
aws --version
sam --version
python --version
node --version

$Region = "us-east-2"
$Account = aws sts get-caller-identity --query Account --output text
$MainStack = "cloudtask-attachment-test-main"
$FilesStack = "cloudtask-attachment-test-files"
$Bucket = "cloudtask-attachment-test-$Account-$Region"
$Domain = "cloudtask-test-$Account-$Region"
$ParameterPrefix = "/cloudtask-attachment-test"
```

Confirm that the account is the intended account. Inspect these read-only
checks; stop if either stack, any parameter, or the Cognito domain already exists.
The bucket name must also be available; another account may already own it.

```powershell
aws cloudformation list-stacks --region $Region `
  --query "StackSummaries[?StackName=='$MainStack' || StackName=='$FilesStack'].[StackName,StackStatus]" --output table
aws ssm get-parameters-by-path --region $Region --path $ParameterPrefix --recursive `
  --query "Parameters[].Name" --output table
aws cognito-idp describe-user-pool-domain --region $Region --domain $Domain `
  --query "DomainDescription.Domain" --output text
```

Use unique names if needed, updating the variables consistently. A failed
deployment must be investigated rather than pointed at an existing bucket.

## 2. Create the test main stack

```powershell
cd infra\sam\main-service
sam build
sam deploy --region $Region --stack-name $MainStack --s3-prefix $MainStack `
  --resolve-s3 --capabilities CAPABILITY_IAM --confirm-changeset `
  --parameter-overrides "FrontendOrigin=http://localhost:5173" `
    "AttachmentsStackName=$FilesStack" "FilesBucketName=$Bucket" `
    "ParameterPrefix=$ParameterPrefix" "CognitoDomainPrefix=$Domain"
```

Review the change set before confirming. It should create the new test stack's
resources, not update the existing application. If `sam build` cannot find
Python 3.14, install it or use `sam build --use-container` with Docker running.

## 3. Create the test attachment stack

```powershell
cd ..\attachments-service
sam build
sam deploy --region $Region --stack-name $FilesStack --s3-prefix $FilesStack `
  --resolve-s3 --capabilities CAPABILITY_NAMED_IAM --confirm-changeset `
  --parameter-overrides "FrontendOrigin=http://localhost:5173" `
    "MainServiceStackName=$MainStack" "FilesBucketName=$Bucket" `
    "ParameterPrefix=$ParameterPrefix"
```

Review the change set before confirming. It should create a new bucket and test
resources; it must not update the existing stack or bucket. Confirm that the
deployment succeeds before proceeding.

## 4. Run the website

```powershell
$Main = aws cloudformation describe-stacks --stack-name $MainStack --region $Region | ConvertFrom-Json
$Files = aws cloudformation describe-stacks --stack-name $FilesStack --region $Region | ConvertFrom-Json
$TodoApi = ($Main.Stacks[0].Outputs | Where-Object OutputKey -eq "MainHttpApi").OutputValue
$FilesApi = ($Files.Stacks[0].Outputs | Where-Object OutputKey -eq "FilesApi").OutputValue
$Pool = ($Main.Stacks[0].Outputs | Where-Object OutputKey -eq "TodoUserPool").OutputValue
$Client = ($Main.Stacks[0].Outputs | Where-Object OutputKey -eq "TodoUserPoolClient").OutputValue

cd ..\..\..\apps\web
@"
VITE_TODO_API_ENDPOINT=$TodoApi
VITE_FILES_API_ENDPOINT=$FilesApi
VITE_COGNITO_USER_POOL_ID=$Pool
VITE_COGNITO_CLIENT_ID=$Client
VITE_AWS_REGION=$Region
VITE_CHATBOT_WS_ENDPOINT=
USE_PROXY=false
"@ | Set-Content -Encoding utf8 .env.attachment-test.local
npm ci
npm run dev -- --mode attachment-test --strictPort
```

Open `http://localhost:5173`. The strict port is important: both API and S3
CORS are configured for that exact origin. The assistant is unavailable in this
test. The mode-specific environment file is local and ignored by Git.

## 5. Exercise the flow

Register and confirm a test user in the new Cognito pool. Create a task, upload
a small file, reopen the task, open the file, and delete it. Repeat with a
filename containing spaces and special characters. Upload another file and
delete the task; its attachment should also be removed. Register a second test
user and check that the first user's task is not visible.

Never share passwords, tokens, signed URLs, or full environment files when
reporting errors. A live two-user authorization test should additionally try
the first user's attachment API routes with the second user's token; merely
seeing an empty task list does not prove those routes are protected.

When testing is finished, review the test resources and AWS costs before
cleaning up. CloudFormation may require the test S3 bucket to be emptied before
its stack can be deleted. Do not delete the original application's resources.
