// Search relevance & cost benchmark: Cosmos DB (NoSQL) vs Azure AI Search
// Deploys shared ingestion + evaluation infrastructure. Indexes/containers for both engines
// receive IDENTICAL chunks, embeddings and permission metadata from one pipeline.
targetScope = 'resourceGroup'

@description('Azure region for all resources.')
param location string = resourceGroup().location

@description('Short prefix used in resource names (3-8 lowercase chars).')
@minLength(3)
@maxLength(8)
param prefix string = 'sbench'

@description('Embedding dimensions (text-embedding-3-large supports reduced dimensions).')
param vectorDimensions int = 1024

@description('Embedding model deployment.')
param embeddingModel string = 'text-embedding-3-large'
param embeddingModelVersion string = '1'
@description('Embedding capacity in thousands of tokens per minute.')
param embeddingCapacity int = 350

@description('Chat model used only for optional LLM-as-judge labelling.')
param judgeModel string = 'gpt-4.1-mini'
param judgeModelVersion string = '2025-04-14'
param judgeCapacity int = 100

@description('Azure AI Search SKU. S1 for the subset phase; scale partitions for the full 300 GB run.')
@allowed([ 'basic', 'standard', 'standard2', 'standard3', 'storage_optimized_l1' ])
param searchSku string = 'standard'
param searchReplicas int = 1
param searchPartitions int = 1

@description('Autoscale ceiling (RU/s) for each Cosmos DB container.')
param cosmosMaxThroughput int = 10000

@description('Existing storage account holding the Azure Files shares to index (leave empty to skip).')
param filesStorageAccountName string = ''
param filesStorageResourceGroup string = resourceGroup().name

@description('Container image for the benchmark CLI. Placeholder until the image is pushed to the registry.')
param containerImage string = 'mcr.microsoft.com/k8se/quickstart-jobs:latest'

@description('Comma-separated SharePoint site IDs (hostname,siteCollectionId,webId).')
param sharePointSiteIds string = ''
@description('Comma-separated Azure Files share names.')
param fileShares string = ''

@description('Optional: object ID of a human operator to grant data-plane access for local runs.')
param operatorPrincipalId string = ''

@description('Create scheduled incremental ingestion jobs (permission freshness, H8). Enable after the first full load.')
param enableIncrementalSchedule bool = false
@description('Cron for incremental ingestion. The replica timeout is kept below the interval so runs never overlap.')
param incrementalCron string = '*/15 * * * *'
param incrementalTimeoutSeconds int = 840

var suffix = toLower(uniqueString(resourceGroup().id, prefix))
var names = {
  identity: '${prefix}-id-${suffix}'
  logs: '${prefix}-log-${suffix}'
  appInsights: '${prefix}-appi-${suffix}'
  registry: '${prefix}acr${suffix}'
  storage: take('${prefix}st${suffix}', 24)
  cosmos: '${prefix}-cosmos-${suffix}'
  search: '${prefix}-srch-${suffix}'
  openai: '${prefix}-aoai-${suffix}'
  acaEnv: '${prefix}-cae-${suffix}'
}

// Cost Management split (test plan section 10): bench-engine = cosmos | search | shared
var tagShared = { 'bench-engine': 'shared' }
var tagCosmos = { 'bench-engine': 'cosmos' }
var tagSearch = { 'bench-engine': 'search' }

// Built-in role definition IDs
var roles = {
  acrPull: '7f951dda-4ed3-4680-a7ca-43fe172d538d'
  blobDataContributor: 'ba92f5b4-2d11-453d-a403-e96b0029c9fe'
  searchIndexDataContributor: '8ebe5a00-799e-43f5-93ac-243d3dce84a7'
  searchServiceContributor: '7ca78c08-252a-4471-8644-bb5ff32d4ba0'
  openAiUser: '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd'
}
var cosmosDataContributorRoleId = '00000000-0000-0000-0000-000000000002'

// ---------------------------------------------------------------- identity & observability
resource uami 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: names.identity
  location: location
  tags: tagShared
}

resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: names.logs
  location: location
  tags: tagShared
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
  }
}

resource appInsights 'Microsoft.Insights/components@2020-02-02' = {
  name: names.appInsights
  location: location
  tags: tagShared
  kind: 'web'
  properties: {
    Application_Type: 'web'
    WorkspaceResourceId: logs.id
  }
}

// ---------------------------------------------------------------- registry & run storage
resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: names.registry
  location: location
  tags: tagShared
  sku: { name: 'Basic' }
  properties: { adminUserEnabled: false }
}

resource acrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(registry.id, uami.id, roles.acrPull)
  scope: registry
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.acrPull)
    principalId: uami.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: names.storage
  location: location
  tags: tagShared
  sku: { name: 'Standard_LRS' }
  kind: 'StorageV2'
  properties: {
    allowSharedKeyAccess: false
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
  }
}

resource blobService 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' = {
  parent: storage
  name: 'default'
}

resource runsContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: blobService
  name: 'runs'
}

resource blobContributor 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(storage.id, uami.id, roles.blobDataContributor)
  scope: storage
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.blobDataContributor)
    principalId: uami.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

// ---------------------------------------------------------------- Azure OpenAI
resource openai 'Microsoft.CognitiveServices/accounts@2024-10-01' = {
  name: names.openai
  location: location
  tags: tagShared
  kind: 'OpenAI'
  sku: { name: 'S0' }
  properties: {
    customSubDomainName: names.openai
    disableLocalAuth: true
    publicNetworkAccess: 'Enabled'
  }
}

resource embeddingDeployment 'Microsoft.CognitiveServices/accounts/deployments@2024-10-01' = {
  parent: openai
  name: embeddingModel
  sku: {
    name: 'Standard'
    capacity: embeddingCapacity
  }
  properties: {
    model: {
      format: 'OpenAI'
      name: embeddingModel
      version: embeddingModelVersion
    }
  }
}

resource judgeDeployment 'Microsoft.CognitiveServices/accounts/deployments@2024-10-01' = {
  parent: openai
  name: judgeModel
  dependsOn: [ embeddingDeployment ] // deployments on one account must be serialised
  sku: {
    name: 'GlobalStandard'
    capacity: judgeCapacity
  }
  properties: {
    model: {
      format: 'OpenAI'
      name: judgeModel
      version: judgeModelVersion
    }
  }
}

resource openAiUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(openai.id, uami.id, roles.openAiUser)
  scope: openai
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.openAiUser)
    principalId: uami.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

// ---------------------------------------------------------------- Cosmos DB (NoSQL) with vector + full-text search
resource cosmos 'Microsoft.DocumentDB/databaseAccounts@2025-10-15' = {
  name: names.cosmos
  location: location
  tags: tagCosmos
  kind: 'GlobalDocumentDB'
  properties: {
    databaseAccountOfferType: 'Standard'
    disableLocalAuth: true
    consistencyPolicy: { defaultConsistencyLevel: 'Session' }
    locations: [
      {
        locationName: location
        failoverPriority: 0
        isZoneRedundant: false
      }
    ]
    capabilities: [
      { name: 'EnableNoSQLVectorSearch' }
      { name: 'EnableNoSQLFullTextSearch' }
    ]
  }
}

resource cosmosDb 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases@2025-10-15' = {
  parent: cosmos
  name: 'searchbench'
  properties: {
    resource: { id: 'searchbench' }
  }
}

// One container per vector index type: vector policies are immutable after creation.
var cosmosContainers = [
  { name: 'chunks_diskann', indexType: 'diskANN' }
  { name: 'chunks_qflat', indexType: 'quantizedFlat' }
]

resource chunkContainers 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers@2025-10-15' = [for c in cosmosContainers: {
  parent: cosmosDb
  name: c.name
  properties: {
    resource: {
      id: c.name
      partitionKey: {
        paths: [ '/doc_id' ]
        kind: 'Hash'
        version: 2
      }
      indexingPolicy: {
        indexingMode: 'consistent'
        automatic: true
        includedPaths: [ { path: '/*' } ]
        excludedPaths: [
          { path: '/"_etag"/?' }
          { path: '/vector/*' }
        ]
        vectorIndexes: [
          {
            path: '/vector'
            type: c.indexType
          }
        ]
        fullTextIndexes: [
          { path: '/text' }
          { path: '/text_norm' }
          { path: '/title' }
        ]
      }
      vectorEmbeddingPolicy: {
        vectorEmbeddings: [
          {
            path: '/vector'
            dataType: 'float32'
            distanceFunction: 'cosine'
            dimensions: vectorDimensions
          }
        ]
      }
      fullTextPolicy: {
        defaultLanguage: 'es-ES'
        fullTextPaths: [
          { path: '/text', language: 'es-ES' }
          { path: '/text_norm', language: 'es-ES' }
          { path: '/title', language: 'es-ES' }
        ]
      }
    }
    options: {
      autoscaleSettings: { maxThroughput: cosmosMaxThroughput }
    }
  }
}]

resource cosmosDataContributor 'Microsoft.DocumentDB/databaseAccounts/sqlRoleAssignments@2025-10-15' = {
  parent: cosmos
  name: guid(cosmos.id, uami.id, cosmosDataContributorRoleId)
  properties: {
    roleDefinitionId: '${cosmos.id}/sqlRoleDefinitions/${cosmosDataContributorRoleId}'
    principalId: uami.properties.principalId
    scope: cosmos.id
  }
}

resource cosmosOperator 'Microsoft.DocumentDB/databaseAccounts/sqlRoleAssignments@2025-10-15' = if (!empty(operatorPrincipalId)) {
  parent: cosmos
  name: guid(cosmos.id, operatorPrincipalId, cosmosDataContributorRoleId)
  properties: {
    roleDefinitionId: '${cosmos.id}/sqlRoleDefinitions/${cosmosDataContributorRoleId}'
    principalId: operatorPrincipalId
    scope: cosmos.id
  }
}

// ---------------------------------------------------------------- Azure AI Search
resource search 'Microsoft.Search/searchServices@2024-06-01-preview' = {
  name: names.search
  location: location
  tags: tagSearch
  sku: { name: searchSku }
  identity: { type: 'SystemAssigned' }
  properties: {
    replicaCount: searchReplicas
    partitionCount: searchPartitions
    hostingMode: 'default'
    semanticSearch: 'standard'
    publicNetworkAccess: 'enabled'
    authOptions: {
      aadOrApiKey: { aadAuthFailureMode: 'http401WithBearerChallenge' }
    }
  }
}

resource searchDataContributor 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(search.id, uami.id, roles.searchIndexDataContributor)
  scope: search
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.searchIndexDataContributor)
    principalId: uami.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

resource searchServiceContributor 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(search.id, uami.id, roles.searchServiceContributor)
  scope: search
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.searchServiceContributor)
    principalId: uami.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

// ---------------------------------------------------------------- Azure Files read access (backup semantics, reads SDDL + content)
module filesAccess 'modules/files-rbac.bicep' = if (!empty(filesStorageAccountName)) {
  name: 'files-rbac'
  scope: resourceGroup(filesStorageResourceGroup)
  params: {
    storageAccountName: filesStorageAccountName
    principalId: uami.properties.principalId
  }
}

// ---------------------------------------------------------------- Container Apps jobs (one image, several commands)
resource acaEnv 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: names.acaEnv
  location: location
  tags: tagShared
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logs.properties.customerId
        sharedKey: logs.listKeys().primarySharedKey
      }
    }
    workloadProfiles: [
      {
        name: 'Consumption'
        workloadProfileType: 'Consumption'
      }
    ]
  }
}

var commonEnv = [
  { name: 'AZURE_CLIENT_ID', value: uami.properties.clientId }
  { name: 'COSMOS_ENDPOINT', value: cosmos.properties.documentEndpoint }
  { name: 'COSMOS_DATABASE', value: 'searchbench' }
  { name: 'SEARCH_ENDPOINT', value: 'https://${search.name}.search.windows.net' }
  { name: 'AOAI_ENDPOINT', value: openai.properties.endpoint }
  { name: 'AOAI_EMBEDDING_DEPLOYMENT', value: embeddingDeployment.name }
  { name: 'AOAI_JUDGE_DEPLOYMENT', value: judgeDeployment.name }
  { name: 'VECTOR_DIMENSIONS', value: string(vectorDimensions) }
  { name: 'RUNS_BLOB_URL', value: '${storage.properties.primaryEndpoints.blob}runs' }
  { name: 'SHAREPOINT_SITE_IDS', value: sharePointSiteIds }
  { name: 'FILES_ACCOUNT', value: filesStorageAccountName }
  { name: 'FILES_SHARES', value: fileShares }
  { name: 'APPLICATIONINSIGHTS_CONNECTION_STRING', value: appInsights.properties.ConnectionString }
]

var manualJobs = [
  { name: 'ingest-sharepoint', args: [ 'ingest', '--source', 'sharepoint' ], cpu: '2.0', memory: '4Gi', timeout: 86400 }
  { name: 'ingest-files', args: [ 'ingest', '--source', 'azurefiles' ], cpu: '2.0', memory: '4Gi', timeout: 86400 }
  { name: 'evaluate', args: [ 'evaluate', '--queries', '/data/queries.jsonl' ], cpu: '1.0', memory: '2Gi', timeout: 14400 }
  { name: 'loadtest', args: [ 'loadtest', '--per-day', '2000' ], cpu: '1.0', memory: '2Gi', timeout: 14400 }
]
var scheduledJobs = enableIncrementalSchedule ? [
  { name: 'incr-sharepoint', args: [ 'ingest', '--source', 'sharepoint', '--incremental' ], cpu: '1.0', memory: '2Gi', timeout: incrementalTimeoutSeconds }
  { name: 'incr-files', args: [ 'ingest', '--source', 'azurefiles', '--incremental' ], cpu: '1.0', memory: '2Gi', timeout: incrementalTimeoutSeconds }
] : []

resource caJobs 'Microsoft.App/jobs@2024-03-01' = [for j in manualJobs: {
  name: '${prefix}-${j.name}'
  location: location
  tags: tagShared
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${uami.id}': {} }
  }
  dependsOn: [ acrPull ]
  properties: {
    environmentId: acaEnv.id
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: 'Manual'
      replicaTimeout: j.timeout
      replicaRetryLimit: 1
      manualTriggerConfig: {
        parallelism: 1
        replicaCompletionCount: 1
      }
      registries: [
        {
          server: registry.properties.loginServer
          identity: uami.id
        }
      ]
    }
    template: {
      containers: [
        {
          name: 'searchbench'
          image: containerImage
          args: j.args
          env: commonEnv
          resources: {
            cpu: json(j.cpu)
            memory: j.memory
          }
        }
      ]
    }
  }
}]

// Incremental ingestion for permission freshness (H8 / T-SEC-6). No client retry: a failed run is
// picked up by the next one because the delta link only advances when every change was processed.
resource scheduledIngest 'Microsoft.App/jobs@2024-03-01' = [for j in scheduledJobs: {
  name: '${prefix}-${j.name}'
  location: location
  tags: tagShared
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${uami.id}': {} }
  }
  dependsOn: [ acrPull ]
  properties: {
    environmentId: acaEnv.id
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: 'Schedule'
      replicaTimeout: j.timeout
      replicaRetryLimit: 0
      scheduleTriggerConfig: {
        cronExpression: incrementalCron
        parallelism: 1
        replicaCompletionCount: 1
      }
      registries: [
        {
          server: registry.properties.loginServer
          identity: uami.id
        }
      ]
    }
    template: {
      containers: [
        {
          name: 'searchbench'
          image: containerImage
          args: j.args
          env: commonEnv
          resources: {
            cpu: json(j.cpu)
            memory: j.memory
          }
        }
      ]
    }
  }
}]

output identityClientId string = uami.properties.clientId
output identityPrincipalId string = uami.properties.principalId
output registryLoginServer string = registry.properties.loginServer
output cosmosEndpoint string = cosmos.properties.documentEndpoint
output searchEndpoint string = 'https://${search.name}.search.windows.net'
output openAiEndpoint string = openai.properties.endpoint
output runsBlobUrl string = '${storage.properties.primaryEndpoints.blob}runs'
