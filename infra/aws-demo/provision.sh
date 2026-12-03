#!/usr/bin/env bash
# Creates the AWS resources for the client demo (Jakarta). Safe to re-run: each
# step is skipped once its id is in state.local. Remove everything: teardown.sh.
# Needs: AWS CLI signed in (`aws login`), Git Bash or Linux.
set -euo pipefail
export AWS_PAGER="" MSYS_NO_PATHCONV=1
cd "$(dirname "$0")"

REGION=ap-southeast-3
NAME=estate-command-demo
INSTANCE_TYPE=${INSTANCE_TYPE:-t3.xlarge}
KB_ID=${KB_ID:-ZLLOI0TKZB}
STATE=state.local
touch "$STATE"; . "./$STATE"
save() { echo "$1='$2'" >> "$STATE"; eval "$1='$2'"; }
tags() { echo "ResourceType=$1,Tags=[{Key=Name,Value=$NAME},{Key=Project,Value=$NAME}]"; }

ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
BUCKET=${BUCKET:-$NAME-$ACCOUNT}
[ -n "${ORIGIN_SECRET:-}" ] || save ORIGIN_SECRET "$(openssl rand -hex 24)"

# ── 1. private bucket for the one-off transfer ──────────────────────────────
if ! aws s3api head-bucket --bucket "$BUCKET" >/dev/null 2>&1; then
  aws s3api create-bucket --bucket "$BUCKET" --region $REGION \
    --create-bucket-configuration LocationConstraint=$REGION >/dev/null
  aws s3api put-public-access-block --bucket "$BUCKET" --public-access-block-configuration \
    BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
  aws s3api put-bucket-tagging --bucket "$BUCKET" --tagging "TagSet=[{Key=Project,Value=$NAME}]"
  echo "bucket created"
fi
grep -q '^BUCKET=' "$STATE" || save BUCKET "$BUCKET"

# ── 2. the server's own permissions (no access keys on the server) ──────────
ROLE=$NAME-server
if ! aws iam get-role --role-name $ROLE >/dev/null 2>&1; then
  cat > trust.local.json <<'EOF'
{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"ec2.amazonaws.com"},"Action":"sts:AssumeRole"}]}
EOF
  aws iam create-role --role-name $ROLE --assume-role-policy-document file://trust.local.json \
    --tags Key=Project,Value=$NAME >/dev/null
  echo "role created"
fi
cat > policy.local.json <<EOF
{"Version":"2012-10-17","Statement":[
 {"Sid":"NovaOnly","Effect":"Allow",
  "Action":["bedrock:InvokeModel","bedrock:InvokeModelWithResponseStream","bedrock:GetInferenceProfile"],
  "Resource":["arn:aws:bedrock:*::foundation-model/amazon.nova-*",
              "arn:aws:bedrock:*:$ACCOUNT:inference-profile/*.amazon.nova-*"]},
 {"Sid":"DocumentsSearch","Effect":"Allow","Action":["bedrock:Retrieve","bedrock:RetrieveAndGenerate"],
  "Resource":"arn:aws:bedrock:us-east-1:$ACCOUNT:knowledge-base/$KB_ID"},
 {"Sid":"DocumentsGenerate","Effect":"Allow","Action":"bedrock:RetrieveAndGenerate","Resource":"*"},
 {"Sid":"ReadTransfer","Effect":"Allow","Action":"s3:GetObject","Resource":"arn:aws:s3:::$BUCKET/transfer/*"},
 {"Sid":"ListTransfer","Effect":"Allow","Action":"s3:ListBucket","Resource":"arn:aws:s3:::$BUCKET",
  "Condition":{"StringLike":{"s3:prefix":"transfer/*"}}}
]}
EOF
aws iam put-role-policy --role-name $ROLE --policy-name $NAME --policy-document file://policy.local.json
aws iam attach-role-policy --role-name $ROLE --policy-arn arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore
if ! aws iam get-instance-profile --instance-profile-name $ROLE >/dev/null 2>&1; then
  aws iam create-instance-profile --instance-profile-name $ROLE >/dev/null
  aws iam add-role-to-instance-profile --instance-profile-name $ROLE --role-name $ROLE
fi

# ── 3. firewall: web traffic from CloudFront only, no SSH ───────────────────
if [ -z "${SG_ID:-}" ]; then
  VPC=$(aws ec2 describe-vpcs --region $REGION --filters Name=isDefault,Values=true --query 'Vpcs[0].VpcId' --output text)
  save SG_ID "$(aws ec2 create-security-group --region $REGION --vpc-id "$VPC" --group-name $NAME \
    --description 'Estate Command demo: HTTP from CloudFront only' \
    --tag-specifications "$(tags security-group)" --query GroupId --output text)"
  PL=$(aws ec2 describe-managed-prefix-lists --region $REGION \
    --filters Name=prefix-list-name,Values=com.amazonaws.global.cloudfront.origin-facing \
    --query 'PrefixLists[0].PrefixListId' --output text)
  aws ec2 authorize-security-group-ingress --region $REGION --group-id "$SG_ID" \
    --ip-permissions "IpProtocol=tcp,FromPort=80,ToPort=80,PrefixListIds=[{PrefixListId=$PL}]" >/dev/null
  echo "firewall created"
fi

# ── 4. the server ───────────────────────────────────────────────────────────
if [ -z "${INSTANCE_ID:-}" ]; then
  AMI=$(aws ssm get-parameter --region $REGION \
    --name /aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id \
    --query Parameter.Value --output text)
  # a new instance profile takes a few seconds to be usable
  for attempt in 1 2 3 4 5 6; do
    if ID=$(aws ec2 run-instances --region $REGION --image-id "$AMI" --instance-type "$INSTANCE_TYPE" \
        --security-group-ids "$SG_ID" --iam-instance-profile Name=$ROLE --user-data file://user-data.sh \
        --metadata-options HttpTokens=required,HttpPutResponseHopLimit=2 \
        --block-device-mappings 'DeviceName=/dev/sda1,Ebs={VolumeSize=100,VolumeType=gp3,Encrypted=true,DeleteOnTermination=true}' \
        --tag-specifications "$(tags instance)" "$(tags volume)" \
        --count 1 --query 'Instances[0].InstanceId' --output text 2>run.local.err); then break; fi
    grep -qi 'instance profile' run.local.err && [ $attempt -lt 6 ] || { cat run.local.err; exit 1; }
    sleep 10
  done
  save INSTANCE_ID "$ID"
  echo "server launched"
fi
aws ec2 wait instance-running --region $REGION --instance-ids "$INSTANCE_ID"

# ── 5. fixed IP ─────────────────────────────────────────────────────────────
if [ -z "${EIP_ALLOC:-}" ]; then
  save EIP_ALLOC "$(aws ec2 allocate-address --region $REGION --domain vpc \
    --tag-specifications "$(tags elastic-ip)" --query AllocationId --output text)"
fi
aws ec2 associate-address --region $REGION --allocation-id "$EIP_ALLOC" --instance-id "$INSTANCE_ID" >/dev/null
ORIGIN=$(aws ec2 describe-instances --region $REGION --instance-ids "$INSTANCE_ID" \
  --query 'Reservations[0].Instances[0].PublicDnsName' --output text)

# ── 6. CloudFront: the https link, nothing cached ───────────────────────────
if [ -z "${DIST_ID:-}" ]; then
  errors=$(for c in 400 403 404 405 414 416 500 501 502 503 504; do
    printf '{"ErrorCode":%s,"ErrorCachingMinTTL":0},' $c; done)
  cat > cloudfront.local.json <<EOF
{"DistributionConfig":{
  "CallerReference":"$NAME-$(date +%s)","Comment":"$NAME","Enabled":true,
  "PriceClass":"PriceClass_200","HttpVersion":"http2and3",
  "Origins":{"Quantity":1,"Items":[{"Id":"server","DomainName":"$ORIGIN",
    "CustomHeaders":{"Quantity":1,"Items":[{"HeaderName":"X-Origin-Verify","HeaderValue":"$ORIGIN_SECRET"}]},
    "CustomOriginConfig":{"HTTPPort":80,"HTTPSPort":443,"OriginProtocolPolicy":"http-only",
      "OriginReadTimeout":60,"OriginKeepaliveTimeout":5}}]},
  "DefaultCacheBehavior":{"TargetOriginId":"server","ViewerProtocolPolicy":"redirect-to-https",
    "AllowedMethods":{"Quantity":7,"Items":["GET","HEAD","OPTIONS","PUT","PATCH","POST","DELETE"],
      "CachedMethods":{"Quantity":2,"Items":["GET","HEAD"]}},
    "Compress":true,
    "CachePolicyId":"4135ea2d-6df8-44a3-9df3-4b5a84be39ad",
    "OriginRequestPolicyId":"216adef6-5c7f-47e4-b989-5492eafa07d3"},
  "CustomErrorResponses":{"Quantity":11,"Items":[${errors%,}]}
 },
 "Tags":{"Items":[{"Key":"Project","Value":"$NAME"}]}}
EOF
  read -r ID DOMAIN < <(aws cloudfront create-distribution-with-tags \
    --distribution-config-with-tags file://cloudfront.local.json \
    --query '[Distribution.Id,Distribution.DomainName]' --output text | tr -d '\r')
  save DIST_ID "$ID"; save DOMAIN "$DOMAIN"
  echo "cloudfront created"
fi

rm -f trust.local.json policy.local.json cloudfront.local.json run.local.err
echo "server:  $INSTANCE_ID ($ORIGIN)"
echo "link:    https://$DOMAIN"
