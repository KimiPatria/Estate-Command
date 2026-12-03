#!/bin/bash
# Runs on the server (as root, through Systems Manager): fetch the uploaded
# files, restore the databases, build and start the app.
#   setup-server.sh <bucket>
set -euo pipefail
BUCKET=$1
cd /opt/estate
mkdir -p dumps image app

echo "== files"
aws s3 cp "s3://$BUCKET/transfer/" dumps/ --recursive --only-show-errors
cp dumps/docker-compose.yml dumps/nginx.conf.template dumps/wait_for_db.py .
cp dumps/Dockerfile dumps/requirements.txt image/
tar -xzf dumps/app.tar.gz -C app
chown -R 10001:10001 app

echo "== secrets (made here, never leave the server)"
if [ ! -f .env ]; then
  gen() { echo "Pw1_$(openssl rand -hex 16)"; }
  umask 077
  { echo "PG_ADMIN_PASSWORD=$(gen)"; echo "PG_APP_PASSWORD=$(gen)"
    echo "MSSQL_SA_PASSWORD=$(gen)"; echo "MSSQL_APP_PASSWORD=$(gen)"
    cat dumps/origin.env; } > .env
fi
. ./.env
umask 077
{ cat dumps/settings.env
  echo "DATABASE_URL=postgresql://epms_ro:$PG_APP_PASSWORD@postgres:5432/k3"
  echo "DATABASE_URL_BA=postgresql://epms_ro:$PG_APP_PASSWORD@postgres:5432/ba"
  echo "DATABASE_URL_STAGING=mssql+pyodbc://epms_ro:$MSSQL_APP_PASSWORD@mssql/EPMSStagingDB?driver=ODBC+Driver+18+for+SQL+Server&TrustServerCertificate=yes"
} > app.env
umask 022

echo "== database containers"
docker compose up -d --wait postgres mssql

echo "== PostgreSQL restore"
psql_() { docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -U postgres -qtA "$@"; }
for db in k3 ba; do
  if [ "$(psql_ -c "SELECT count(*) FROM pg_database WHERE datname='$db'")" = "0" ]; then
    psql_ -c "CREATE DATABASE $db"
    docker compose exec -T postgres pg_restore -U postgres -d $db --no-owner --no-privileges --exit-on-error -j 4 "/dumps/$db.dump"
    psql_ -d $db -c "ANALYZE"
    echo "restored $db"
  fi
done
psql_ <<SQL
DO \$\$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'epms_ro') THEN CREATE ROLE epms_ro LOGIN; END IF;
END \$\$;
ALTER ROLE epms_ro PASSWORD '$PG_APP_PASSWORD';
ALTER ROLE epms_ro SET default_transaction_read_only = on;
GRANT pg_read_all_data TO epms_ro;
SQL

echo "== SQL Server restore"
sql_() { docker compose exec -T mssql /opt/mssql-tools18/bin/sqlcmd -S localhost -U sa -P "$MSSQL_SA_PASSWORD" -C -b -h -1 -W "$@"; }
if [ "$(sql_ -Q "SET NOCOUNT ON; SELECT COUNT(*) FROM sys.databases WHERE name='EPMSStagingDB'" | tr -d '[:space:]')" = "0" ]; then
  # the backup holds Windows file paths: move every file into the Linux data folder
  MOVES=$(sql_ -s '|' -Q "SET NOCOUNT ON; RESTORE FILELISTONLY FROM DISK='/dumps/staging.bak'" \
    | awk -F'|' 'NF>3 {ext = ($3=="L") ? "ldf" : "mdf"; n++;
        printf "%sMOVE N'\''%s'\'' TO N'\''/var/opt/mssql/data/staging_%d.%s'\''", (n>1?", ":""), $1, n, ext}')
  sql_ -Q "RESTORE DATABASE [EPMSStagingDB] FROM DISK='/dumps/staging.bak' WITH $MOVES, CHECKSUM"
  echo "restored staging"
fi
sql_ -Q "
IF NOT EXISTS (SELECT 1 FROM sys.server_principals WHERE name='epms_ro')
  CREATE LOGIN epms_ro WITH PASSWORD='$MSSQL_APP_PASSWORD';
ELSE ALTER LOGIN epms_ro WITH PASSWORD='$MSSQL_APP_PASSWORD';"
sql_ -d EPMSStagingDB -Q "
IF EXISTS (SELECT 1 FROM sys.database_principals WHERE name='epms_ro') ALTER USER epms_ro WITH LOGIN = epms_ro;
ELSE CREATE USER epms_ro FOR LOGIN epms_ro;
ALTER ROLE db_datareader ADD MEMBER epms_ro;"

echo "== app"
docker compose build --quiet app
docker compose up -d
echo "== done"
docker compose ps --format 'table {{.Service}}\t{{.Status}}'
