@description('Public half of your SSH key, for example the contents of id_rsa.pub. Never enter a private key.')
param sshPublicKey string

@description('Your current public IPv4 address, without a prefix length. Only this address can connect over SSH.')
@minLength(7)
@maxLength(15)
param adminIPv4 string

@description('Azure region for all resources. Choose a region with Basv2 availability.')
param location string = 'centralindia'

@description('Start with 8 GiB for a small workspace or choose 16 GiB for more strategies and feeds.')
@allowed([
  'Standard_B2as_v2'
  'Standard_B4as_v2'
])
param vmSize string = 'Standard_B2as_v2'

@description('Linux administrator username for SSH.')
@minLength(1)
@maxLength(32)
param user string = 'volrix'

var name = 'volrix-${uniqueString(resourceGroup().id)}'
var strategyLimit = vmSize == 'Standard_B2as_v2' ? '4g' : '8g'

resource ip 'Microsoft.Network/publicIPAddresses@2024-05-01' = {
  name: '${name}-ip'
  location: location
  sku: {
    name: 'Standard'
  }
  properties: {
    publicIPAllocationMethod: 'Static'
    publicIPAddressVersion: 'IPv4'
    dnsSettings: {
      domainNameLabel: name
      domainNameLabelScope: 'ResourceGroupReuse'
    }
  }
}

resource firewall 'Microsoft.Network/networkSecurityGroups@2024-05-01' = {
  name: '${name}-firewall'
  location: location
  properties: {
    securityRules: [
      for rule in [
        { name: 'HTTPS', port: '443', source: 'Internet', priority: 100 }
        { name: 'SSH', port: '22', source: '${adminIPv4}/32', priority: 110 }
      ]: {
        name: rule.name
        properties: {
          priority: rule.priority
          access: 'Allow'
          direction: 'Inbound'
          protocol: 'Tcp'
          sourcePortRange: '*'
          sourceAddressPrefix: rule.source
          destinationPortRange: rule.port
          destinationAddressPrefix: '*'
        }
      }
    ]
  }
}

resource network 'Microsoft.Network/virtualNetworks@2024-05-01' = {
  name: '${name}-network'
  location: location
  properties: {
    addressSpace: {
      addressPrefixes: ['10.42.0.0/16']
    }
    subnets: [
      {
        name: 'workspace'
        properties: {
          addressPrefix: '10.42.0.0/24'
        }
      }
    ]
  }
}

resource nic 'Microsoft.Network/networkInterfaces@2024-05-01' = {
  name: '${name}-nic'
  location: location
  properties: {
    networkSecurityGroup: {
      id: firewall.id
    }
    ipConfigurations: [
      {
        name: 'primary'
        properties: {
          privateIPAllocationMethod: 'Dynamic'
          subnet: {
            id: network.properties.subnets[0].id
          }
          publicIPAddress: {
            id: ip.id
          }
        }
      }
    ]
  }
}

var hostname = ip.properties.dnsSettings.fqdn
var bootstrap = replace(loadTextContent('cloud-init.sh'), '#!/bin/bash', '#!/bin/bash\nset -- ${hostname} ${strategyLimit}')

resource vm 'Microsoft.Compute/virtualMachines@2024-07-01' = {
  name: name
  location: location
  properties: {
    hardwareProfile: {
      vmSize: vmSize
    }
    storageProfile: {
      imageReference: {
        publisher: 'Canonical'
        offer: 'ubuntu-24_04-lts'
        sku: 'server'
        version: 'latest'
      }
      osDisk: {
        createOption: 'FromImage'
        diskSizeGB: 128
        managedDisk: {
          storageAccountType: 'StandardSSD_LRS'
        }
      }
    }
    osProfile: {
      computerName: name
      adminUsername: user
      customData: base64(bootstrap)
      linuxConfiguration: {
        disablePasswordAuthentication: true
        ssh: {
          publicKeys: [
            {
              path: '/home/${user}/.ssh/authorized_keys'
              keyData: sshPublicKey
            }
          ]
        }
      }
    }
    networkProfile: {
      networkInterfaces: [
        {
          id: nic.id
        }
      ]
    }
  }
}

output workspaceUrl string = 'https://${hostname}'
output staticIPv4 string = ip.properties.ipAddress
output sshCommand string = 'ssh ${user}@${hostname}'
