# AWS client demo (Jakarta)

Demo-grade, not production. One EC2 server (`t3.xlarge`, Ubuntu) runs nginx, the
app, PostgreSQL (K3, BA) and SQL Server Developer edition (EPMS staging) in
Docker. CloudFront gives the https link. All resources are tagged
`Project=estate-command-demo`; their ids are in `state.local` (not committed —
keep it, `teardown.sh` and `remote.sh` need it).

```
browser --https--> CloudFront --http + secret header--> nginx -> app -> postgres / mssql
                                                                 app -> Bedrock Nova (us-east-1)
```

- No SSH port and no AWS keys on the server: it is managed through Systems
  Manager and calls Bedrock with its own role (Nova models and the document
  knowledge base only).
- The firewall admits CloudFront only; nginx also checks the secret header.
- The CloudFront-to-server hop is plain http. Fix before production.
- Database passwords are generated on the server (`/opt/estate/.env`). The app
  logs in read-only.
- Accounts, saved reports and chat history on the server are separate from the
  laptop's from the moment of deployment.

## Day to day (Git Bash, after `aws login`)

```bash
cd infra/aws-demo
./remote.sh 'cd /opt/estate && docker compose ps'
./remote.sh 'cd /opt/estate && docker compose logs --tail 80 app'
./remote.sh 'cd /opt/estate && docker compose restart app'
./remote.sh 'cd /opt/estate && docker compose exec -T app python -m access list'
```

Pause (stops the server charge; the disk and fixed IP still cost a little). The
containers start again by themselves, and the link stays the same:

```bash
. ./state.local
aws ec2 stop-instances  --region ap-southeast-3 --instance-ids $INSTANCE_ID
aws ec2 start-instances --region ap-southeast-3 --instance-ids $INSTANCE_ID
```

Delete everything, databases included: `./teardown.sh --yes`

## First deployment

1. `./provision.sh`
2. Database copies into one folder: `k3.dump`, `ba.dump` (`pg_dump -Fc`) and
   `staging.bak` (`BACKUP DATABASE ... WITH COPY_ONLY, COMPRESSION`).
3. `python infra/aws-demo/package.py <folder>`, add `origin.env` containing
   `ORIGIN_SECRET=...` from `state.local`, upload the folder to
   `s3://<bucket>/transfer/`.
4. `./remote.sh` : copy `setup-server.sh` from the bucket and run it with the
   bucket name.
5. Delete the uploaded files and the local copies.

## Updating the app code later

The code is `/opt/estate/app` on the server. The transfer bucket was deleted
after the first deployment; `./provision.sh` creates it again. Upload only the
changed files through the bucket, restart the app, then empty the bucket. Do not unpack a full `app.tar.gz` over
it: that overwrites the server's accounts, reports and chat history.
Rebuild (`docker compose up -d --build app`) only when `requirements.txt` changes.
