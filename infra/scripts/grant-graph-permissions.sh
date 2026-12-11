#!/usr/bin/env bash
# Grants application permissions to the benchmark's managed identity. Bicep cannot grant
# Microsoft Graph / SharePoint app roles, so a Privileged Role Administrator runs this once.
# Least privilege: swap Sites.Read.All for Sites.Selected and grant per-site access afterwards.
set -euo pipefail
UAMI_PRINCIPAL_ID="${1:?usage: $0 <managed-identity-principal-id>}"

GRAPH_APP_ID="00000003-0000-0000-c000-000000000000"
SPO_APP_ID="00000003-0000-0ff1-ce00-000000000000"

grant() {
  local resource_app_id="$1" role="$2"
  local resource_sp role_id
  resource_sp=$(az ad sp show --id "$resource_app_id" --query id -o tsv)
  role_id=$(az ad sp show --id "$resource_app_id" \
    --query "appRoles[?value=='${role}' && contains(allowedMemberTypes, 'Application')].id | [0]" -o tsv)
  echo "Granting ${role} on ${resource_app_id}"
  az rest --method POST \
    --uri "https://graph.microsoft.com/v1.0/servicePrincipals/${UAMI_PRINCIPAL_ID}/appRoleAssignments" \
    --headers "Content-Type=application/json" \
    --body "{\"principalId\":\"${UAMI_PRINCIPAL_ID}\",\"resourceId\":\"${resource_sp}\",\"appRoleId\":\"${role_id}\"}" \
    || echo "  (already granted or failed - check output)"
}

# Microsoft Graph: enumerate drives, read files and their permissions, resolve users/groups/SIDs
grant "$GRAPH_APP_ID" "Sites.Read.All"
grant "$GRAPH_APP_ID" "Files.Read.All"
grant "$GRAPH_APP_ID" "User.Read.All"
grant "$GRAPH_APP_ID" "GroupMember.Read.All"
# SharePoint REST: expand SharePoint site groups (Owners/Members/Visitors) to members
grant "$SPO_APP_ID" "Sites.Read.All"
