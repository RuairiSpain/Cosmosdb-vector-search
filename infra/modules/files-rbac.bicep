// Grants the benchmark identity read access to Azure Files with backup semantics so it can
// read every file and its security descriptor (SDDL) regardless of the file's own NTFS ACL.
param storageAccountName string
param principalId string

// Storage File Data Privileged Reader
var privilegedReaderRoleId = 'b8eda974-7b85-4f76-af95-65846b26df6d'

resource filesAccount 'Microsoft.Storage/storageAccounts@2023-05-01' existing = {
  name: storageAccountName
}

resource privilegedReader 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(filesAccount.id, principalId, privilegedReaderRoleId)
  scope: filesAccount
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', privilegedReaderRoleId)
    principalId: principalId
    principalType: 'ServicePrincipal'
  }
}
