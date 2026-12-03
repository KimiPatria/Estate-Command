#!/usr/bin/env bash
# DELETES the whole demo: server and its disk (with the databases), fixed IP,
# CloudFront link, bucket, firewall and role. Nothing else in the account.
#   teardown.sh --yes
set -euo pipefail
export AWS_PAGER="" MSYS_NO_PATHCONV=1
cd "$(dirname "$0")"
[ "${1:-}" = "--yes" ] || { echo "This deletes the demo and its data. Run: teardown.sh --yes"; exit 1; }
. ./state.local
REGION=ap-southeast-3
NAME=estate-command-demo

if [ -n "${DIST_ID:-}" ]; then
  # a distribution must be disabled, and that change deployed, before deletion
  aws cloudfront get-distribution-config --id "$DIST_ID" --query DistributionConfig > cf.local.json
  sed -i 's/"Enabled": true/"Enabled": false/' cf.local.json
  ETAG=$(aws cloudfront get-distribution-config --id "$DIST_ID" --query ETag --output text | tr -d '\r')
  aws cloudfront update-distribution --id "$DIST_ID" --if-match "$ETAG" --distribution-config file://cf.local.json >/dev/null
  echo "disabling the CloudFront link (a few minutes)..."
  aws cloudfront wait distribution-deployed --id "$DIST_ID"
  ETAG=$(aws cloudfront get-distribution-config --id "$DIST_ID" --query ETag --output text | tr -d '\r')
  aws cloudfront delete-distribution --id "$DIST_ID" --if-match "$ETAG"
  rm -f cf.local.json
fi
if [ -n "${INSTANCE_ID:-}" ]; then
  aws ec2 terminate-instances --region $REGION --instance-ids "$INSTANCE_ID" >/dev/null
  aws ec2 wait instance-terminated --region $REGION --instance-ids "$INSTANCE_ID"
fi
[ -z "${EIP_ALLOC:-}" ] || aws ec2 release-address --region $REGION --allocation-id "$EIP_ALLOC"
[ -z "${SG_ID:-}" ] || aws ec2 delete-security-group --region $REGION --group-id "$SG_ID"
if [ -n "${BUCKET:-}" ]; then
  aws s3 rm "s3://$BUCKET" --recursive --only-show-errors
  aws s3api delete-bucket --bucket "$BUCKET" --region $REGION
fi
ROLE=$NAME-server
aws iam remove-role-from-instance-profile --instance-profile-name $ROLE --role-name $ROLE
aws iam delete-instance-profile --instance-profile-name $ROLE
aws iam detach-role-policy --role-name $ROLE --policy-arn arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore
aws iam delete-role-policy --role-name $ROLE --policy-name $NAME
aws iam delete-role --role-name $ROLE
mv state.local state.deleted.local
echo "demo deleted"
