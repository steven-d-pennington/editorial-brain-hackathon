#!/usr/bin/env bash
#
# S0-05 — scripted CockroachDB Cloud provisioning (PRD §8: "If time permits, script cluster
# creation with ccloud for reproducibility").
#
# Creates a Basic (serverless) cluster in the same AWS region as the Lambdas, creates a dedicated
# least-privilege SQL user for the application, and prints the connection string for
# `make set-db-secret`.
#
# Prerequisites: ccloud CLI (https://www.cockroachlabs.com/docs/cockroachcloud/ccloud-get-started)
#   ccloud auth login
#
# Usage:
#   ./infra/ccloud-setup.sh [cluster-name] [region]
#
# TOOL-CLAIM HONESTY (PRD §13.5): this script is a convenience wrapper around two ccloud commands.
# It is NOT deep enough to claim `ccloud` as a third CockroachDB tool in the submission. The two
# claimed tools remain Distributed Vector Indexing and the Cloud Managed MCP Server, both of which
# are load-bearing. See docs/ARCHITECTURE.md.

set -euo pipefail

CLUSTER_NAME="${1:-editorial-brain}"
REGION="${2:-us-west-2}"
CLOUD_PROVIDER="AWS"
APP_USER="editorial_app"

command -v ccloud >/dev/null 2>&1 || {
  echo "error: ccloud CLI not found. Install it or create the cluster in the console; see README." >&2
  exit 1
}

echo ">> Creating Basic (serverless) cluster '${CLUSTER_NAME}' in ${CLOUD_PROVIDER}/${REGION}"
echo "   (Region must match the Lambda region to avoid cross-region egress — PRD §7.)"

# Already-exists is not an error: this script is meant to be re-runnable.
if ccloud cluster list --output json 2>/dev/null | grep -q "\"name\": *\"${CLUSTER_NAME}\""; then
  echo "   Cluster '${CLUSTER_NAME}' already exists; skipping creation."
else
  ccloud cluster create basic "${CLUSTER_NAME}" \
    --cloud "${CLOUD_PROVIDER}" \
    --region "${REGION}"
fi

echo
echo ">> Creating SQL user '${APP_USER}'"
echo "   ccloud generates and prints the password once — capture it now."
ccloud cluster user create "${CLUSTER_NAME}" "${APP_USER}" || \
  echo "   (user may already exist — continuing)"

echo
echo ">> Connection string:"
ccloud cluster sql "${CLUSTER_NAME}" --print-connection-string || true

cat <<'EOF'

------------------------------------------------------------------------------
Next steps:

1. Grant least privilege (PRD §9). Connect as an admin user and run:

     GRANT CONNECT ON DATABASE defaultdb TO editorial_app;
     GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO editorial_app;
     -- The MCP server gets its own read-only user; do not reuse this one:
     CREATE USER editorial_mcp WITH PASSWORD '<generated>';
     GRANT CONNECT ON DATABASE defaultdb TO editorial_mcp;
     GRANT SELECT ON ALL TABLES IN SCHEMA public TO editorial_mcp;

   Run these AFTER `make schema` — the grants apply to tables that exist at grant time.

2. Store the app connection string in Secrets Manager (never in code or CFN parameters):

     make set-db-secret DATABASE_URL='postgresql://editorial_app:...@...:26257/defaultdb?sslmode=verify-full'

3. Apply the schema:

     make schema DATABASE_URL='...'
------------------------------------------------------------------------------
EOF
