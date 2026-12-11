using './main.bicep'

param prefix = 'sbench'
param location = 'swedencentral'
param vectorDimensions = 1024
param searchSku = 'standard'
param searchReplicas = 1
param searchPartitions = 1
param cosmosMaxThroughput = 10000
// Fill in for your tenant:
param sharePointSiteIds = ''        // e.g. 'contoso.sharepoint.com,<site-collection-guid>,<web-guid>'
param filesStorageAccountName = ''  // existing account with the SMB shares
param filesStorageResourceGroup = ''
param fileShares = ''               // e.g. 'proyectos,comercial'
param operatorPrincipalId = ''
// Turn on after the first full load to measure permission freshness (H8):
param enableIncrementalSchedule = false
