# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Request-shape verification of the Azure provider. Makes NO call to Azure.

Run: .venv/bin/python -m app.cloud.verify.azure_requests

What it does: drives AzureProvider through every operation against an in-process fake of the three services it talks to
(login.microsoftonline.com token endpoint, Azure Resource Manager, prices.azure.com), injected as the httpx transport, so
every recorded request carries the exact URL, query, headers and body the provider would put on the wire. The fake is
stateful and refuses what Azure refuses (a NIC whose NSG, IP or subnet is still `Updating`, a VM whose NIC is not
`Succeeded`, deleting an IP or NSG that is still attached, a bad bearer token, a wrong client secret), so the ordering
and polling in launch/terminate are exercised, not just the final shapes.

The request and response shapes are compared with the Azure REST API specification (Azure/azure-rest-api-specs, the source
of https://learn.microsoft.com/rest/api/compute/virtual-machines/create-or-update and its siblings): Compute 2024-07-01
(virtualMachine.json, computeRPCommon.json), DiskRP 2024-03-02, Network 2024-05-01 (networkSecurityGroup, publicIpAddress,
networkInterface, virtualNetwork), Resources 2024-03-01, Subscriptions 2022-12-01. SPEC below is the slice of those files
that this script's traffic touches (schema properties, readOnly, enums, required, plus the operations' path templates,
query parameters and api-version). Every request body must use only writable spec properties with valid enum values and
carry the required ones; every URL must match a spec operation of the api-version it is sent with; every response the fake
returns must use property names the spec defines, so the fake cannot drift from the real field names the provider reads.
The token request follows https://learn.microsoft.com/entra/identity-platform/v2-oauth2-client-creds-grant-flow and the
price query https://learn.microsoft.com/rest/api/cost-management/retail-prices/azure-retail-prices (no spec file: asserted literally).

terminate() is bounded (azure.SYNC_BUDGET): the cleanup scenarios keep the fake VM in `Deleting` beyond the budget and
check that the call returns, that a daemon thread finishes the NSG/public IP cleanup, that failures are logged without the
secret and tagged lakehouse:cleanup-error, and that a listing sweeps orphans left by a dead process but never a launch in flight.

It proves the requests this code builds match the documented shapes and that documented responses and errors are handled.
It does NOT prove that a real Azure subscription accepts them: no real tenant, subscription, quota, policy, image
availability, VM size/Gen2 support, TLS, real throttling or real long-running-operation timing was involved. Sockets to
anything but loopback are refused while this runs (the connection-refused cases use a genuine refused loopback connection).
"""
import copy
import json
import logging
import re
import socket
import sys
import threading
import time
import urllib.parse
from dataclasses import dataclass
from typing import Any, Callable

import httpx

from app.cloud.providers import azure
from app.cloud.providers.base import Instance, LaunchSpec, ProviderError

SPEC = json.loads(r'''{"ref":{"Subscription":{"required":[],"props":{"id":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"subscriptionId":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"displayName":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"tenantId":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"state":{"ro":true,"enum":["Enabled","Warned","PastDue","Disabled","Deleted"],"open":false,"ref":"?","items":null,"type":"string"},"subscriptionPolicies":{"ro":false,"enum":null,"open":false,"ref":"SubscriptionPolicies","items":null,"type":"object"},"authorizationSource":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"managedByTenants":{"ro":false,"enum":null,"open":false,"ref":null,"items":"?","type":"array"},"tags":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"object"}}},"SubscriptionPolicies":{"required":[],"props":{"locationPlacementId":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"quotaId":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"spendingLimit":{"ro":true,"enum":["On","Off","CurrentPeriodOff"],"open":false,"ref":"?","items":null,"type":"string"}}},"ResourceGroup":{"required":["location"],"props":{"id":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"name":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"type":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"properties":{"ro":false,"enum":null,"open":false,"ref":"ResourceGroupProperties","items":null,"type":null},"location":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"managedBy":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"tags":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"object"}}},"ResourceGroupProperties":{"required":[],"props":{"provisioningState":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"}}},"CloudError":{"required":[],"props":{"error":{"ro":false,"enum":null,"open":false,"ref":"ErrorResponse","items":null,"type":"object"}}},"ErrorResponse":{"required":[],"props":{"code":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"message":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"target":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"details":{"ro":true,"enum":null,"open":false,"ref":null,"items":"ErrorResponse","type":"array"},"additionalInfo":{"ro":true,"enum":null,"open":false,"ref":null,"items":"?","type":"array"}}},"Location":{"required":[],"props":{"id":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"subscriptionId":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"name":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"type":{"ro":true,"enum":["Region","EdgeZone"],"open":false,"ref":"?","items":null,"type":"string"},"displayName":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"regionalDisplayName":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"metadata":{"ro":false,"enum":null,"open":false,"ref":"LocationMetadata","items":null,"type":"object"},"availabilityZoneMappings":{"ro":false,"enum":null,"open":false,"ref":null,"items":"?","type":"array"}}},"LocationMetadata":{"required":[],"props":{"regionType":{"ro":true,"enum":["Physical","Logical"],"open":true,"ref":"?","items":null,"type":"string"},"regionCategory":{"ro":true,"enum":["Recommended","Extended","Other"],"open":true,"ref":"?","items":null,"type":"string"},"geography":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"geographyGroup":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"longitude":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"latitude":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"physicalLocation":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"pairedRegion":{"ro":false,"enum":null,"open":false,"ref":null,"items":"PairedRegion","type":"array"},"homeLocation":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"}}},"PairedRegion":{"required":[],"props":{"name":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"id":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"subscriptionId":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"}}},"VirtualMachineSize":{"required":[],"props":{"name":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"numberOfCores":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"integer"},"osDiskSizeInMB":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"integer"},"resourceDiskSizeInMB":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"integer"},"memoryInMB":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"integer"},"maxDataDiskCount":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"integer"}}},"VirtualMachine":{"required":["location"],"props":{"id":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"name":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"type":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"location":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"tags":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"object"},"plan":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"properties":{"ro":false,"enum":null,"open":false,"ref":"VirtualMachineProperties","items":null,"type":null},"resources":{"ro":true,"enum":null,"open":false,"ref":null,"items":"?","type":"array"},"identity":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"zones":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"array"},"extendedLocation":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":"object"},"managedBy":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"etag":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"}}},"VirtualMachineProperties":{"required":[],"props":{"hardwareProfile":{"ro":false,"enum":null,"open":false,"ref":"HardwareProfile","items":null,"type":null},"scheduledEventsPolicy":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":"object"},"storageProfile":{"ro":false,"enum":null,"open":false,"ref":"StorageProfile","items":null,"type":null},"additionalCapabilities":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"osProfile":{"ro":false,"enum":null,"open":false,"ref":"OSProfile","items":null,"type":null},"networkProfile":{"ro":false,"enum":null,"open":false,"ref":"NetworkProfile","items":null,"type":null},"securityProfile":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"diagnosticsProfile":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"availabilitySet":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":"object"},"virtualMachineScaleSet":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":"object"},"proximityPlacementGroup":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":"object"},"priority":{"ro":false,"enum":["Regular","Low","Spot"],"open":true,"ref":"?","items":null,"type":"string"},"evictionPolicy":{"ro":false,"enum":["Deallocate","Delete"],"open":true,"ref":"?","items":null,"type":"string"},"billingProfile":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"host":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":"object"},"hostGroup":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":"object"},"provisioningState":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"instanceView":{"ro":true,"enum":null,"open":false,"ref":"VirtualMachineInstanceView","items":null,"type":null},"licenseType":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"vmId":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"extensionsTimeBudget":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"platformFaultDomain":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"integer"},"scheduledEventsProfile":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":"object"},"userData":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"capacityReservation":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":"object"},"applicationProfile":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":"object"},"timeCreated":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"}}},"HardwareProfile":{"required":[],"props":{"vmSize":{"ro":false,"enum":["Basic_A0","Basic_A1","Basic_A2","Basic_A3","Basic_A4","Standard_A0","Standard_A1","Standard_A2","Standard_A3","Standard_A4","Standard_A5","Standard_A6","Standard_A7","Standard_A8","Standard_A9","Standard_A10","Standard_A11","Standard_A1_v2","Standard_A2_v2","Standard_A4_v2","Standard_A8_v2","Standard_A2m_v2","Standard_A4m_v2","Standard_A8m_v2","Standard_B1s","Standard_B1ms","Standard_B2s","Standard_B2ms","Standard_B4ms","Standard_B8ms","Standard_D1","Standard_D2","Standard_D3","Standard_D4","Standard_D11","Standard_D12","Standard_D13","Standard_D14","Standard_D1_v2","Standard_D2_v2","Standard_D3_v2","Standard_D4_v2","Standard_D5_v2","Standard_D2_v3","Standard_D4_v3","Standard_D8_v3","Standard_D16_v3","Standard_D32_v3","Standard_D64_v3","Standard_D2s_v3","Standard_D4s_v3","Standard_D8s_v3","Standard_D16s_v3","Standard_D32s_v3","Standard_D64s_v3","Standard_D11_v2","Standard_D12_v2","Standard_D13_v2","Standard_D14_v2","Standard_D15_v2","Standard_DS1","Standard_DS2","Standard_DS3","Standard_DS4","Standard_DS11","Standard_DS12","Standard_DS13","Standard_DS14","Standard_DS1_v2","Standard_DS2_v2","Standard_DS3_v2","Standard_DS4_v2","Standard_DS5_v2","Standard_DS11_v2","Standard_DS12_v2","Standard_DS13_v2","Standard_DS14_v2","Standard_DS15_v2","Standard_DS13-4_v2","Standard_DS13-2_v2","Standard_DS14-8_v2","Standard_DS14-4_v2","Standard_E2_v3","Standard_E4_v3","Standard_E8_v3","Standard_E16_v3","Standard_E32_v3","Standard_E64_v3","Standard_E2s_v3","Standard_E4s_v3","Standard_E8s_v3","Standard_E16s_v3","Standard_E32s_v3","Standard_E64s_v3","Standard_E32-16_v3","Standard_E32-8s_v3","Standard_E64-32s_v3","Standard_E64-16s_v3","Standard_F1","Standard_F2","Standard_F4","Standard_F8","Standard_F16","Standard_F1s","Standard_F2s","Standard_F4s","Standard_F8s","Standard_F16s","Standard_F2s_v2","Standard_F4s_v2","Standard_F8s_v2","Standard_F16s_v2","Standard_F32s_v2","Standard_F64s_v2","Standard_F72s_v2","Standard_G1","Standard_G2","Standard_G3","Standard_G4","Standard_G5","Standard_GS1","Standard_GS2","Standard_GS3","Standard_GS4","Standard_GS5","Standard_GS4-8","Standard_GS4-4","Standard_GS5-16","Standard_GS5-8","Standard_H8","Standard_H16","Standard_H8m","Standard_H16m","Standard_H16r","Standard_H16mr","Standard_L4s","Standard_L8s","Standard_L16s","Standard_L32s","Standard_M64s","Standard_M64ms","Standard_M128s","Standard_M128ms","Standard_M64-32ms","Standard_M64-16ms","Standard_M128-64ms","Standard_M128-32ms","Standard_NC6","Standard_NC12","Standard_NC24","Standard_NC24r","Standard_NC6s_v2","Standard_NC12s_v2","Standard_NC24s_v2","Standard_NC24rs_v2","Standard_NC6s_v3","Standard_NC12s_v3","Standard_NC24s_v3","Standard_NC24rs_v3","Standard_ND6s","Standard_ND12s","Standard_ND24s","Standard_ND24rs","Standard_NV6","Standard_NV12","Standard_NV24"],"open":true,"ref":null,"items":null,"type":"string"},"vmSizeProperties":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":"object"}}},"StorageProfile":{"required":[],"props":{"imageReference":{"ro":false,"enum":null,"open":false,"ref":"ImageReference","items":null,"type":null},"osDisk":{"ro":false,"enum":null,"open":false,"ref":"OSDisk","items":null,"type":null},"dataDisks":{"ro":false,"enum":null,"open":false,"ref":null,"items":"?","type":"array"},"diskControllerType":{"ro":false,"enum":["SCSI","NVMe"],"open":true,"ref":"?","items":null,"type":"string"}}},"ImageReference":{"required":[],"props":{"id":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"publisher":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"offer":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"sku":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"version":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"exactVersion":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"sharedGalleryImageId":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"communityGalleryImageId":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"}}},"OSDisk":{"required":["createOption"],"props":{"osType":{"ro":false,"enum":["Windows","Linux"],"open":false,"ref":null,"items":null,"type":"string"},"encryptionSettings":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"name":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"vhd":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"image":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"caching":{"ro":false,"enum":["None","ReadOnly","ReadWrite"],"open":false,"ref":"?","items":null,"type":"string"},"writeAcceleratorEnabled":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"boolean"},"diffDiskSettings":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"createOption":{"ro":false,"enum":["FromImage","Empty","Attach","Copy","Restore"],"open":true,"ref":"?","items":null,"type":"string"},"diskSizeGB":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"integer"},"managedDisk":{"ro":false,"enum":null,"open":false,"ref":"ManagedDiskParameters","items":null,"type":null},"deleteOption":{"ro":false,"enum":["Delete","Detach"],"open":true,"ref":"?","items":null,"type":"string"}}},"ManagedDiskParameters":{"required":[],"props":{"id":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"storageAccountType":{"ro":false,"enum":["Standard_LRS","Premium_LRS","StandardSSD_LRS","UltraSSD_LRS","Premium_ZRS","StandardSSD_ZRS","PremiumV2_LRS"],"open":true,"ref":"?","items":null,"type":"string"},"diskEncryptionSet":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"securityProfile":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":"object"}}},"OSProfile":{"required":[],"props":{"computerName":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"adminUsername":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"adminPassword":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"customData":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"windowsConfiguration":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"linuxConfiguration":{"ro":false,"enum":null,"open":false,"ref":"LinuxConfiguration","items":null,"type":null},"secrets":{"ro":false,"enum":null,"open":false,"ref":null,"items":"?","type":"array"},"allowExtensionOperations":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"boolean"},"requireGuestProvisionSignal":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"boolean"}}},"NetworkProfile":{"required":[],"props":{"networkInterfaces":{"ro":false,"enum":null,"open":false,"ref":null,"items":"NetworkInterfaceReference","type":"array"},"networkApiVersion":{"ro":false,"enum":["2020-11-01"],"open":true,"ref":null,"items":null,"type":"string"},"networkInterfaceConfigurations":{"ro":false,"enum":null,"open":false,"ref":null,"items":"?","type":"array"}}},"NetworkInterfaceReference":{"required":[],"props":{"id":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"properties":{"ro":false,"enum":null,"open":false,"ref":"NetworkInterfaceReferenceProperties","items":null,"type":null}}},"NetworkInterfaceReferenceProperties":{"required":[],"props":{"primary":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"boolean"},"deleteOption":{"ro":false,"enum":["Delete","Detach"],"open":true,"ref":null,"items":null,"type":"string"}}},"VirtualMachineInstanceView":{"required":[],"props":{"platformUpdateDomain":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"integer"},"platformFaultDomain":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"integer"},"computerName":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"osName":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"osVersion":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"hyperVGeneration":{"ro":false,"enum":["V1","V2"],"open":true,"ref":null,"items":null,"type":"string"},"rdpThumbPrint":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"vmAgent":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"maintenanceRedeployStatus":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"disks":{"ro":false,"enum":null,"open":false,"ref":null,"items":"?","type":"array"},"extensions":{"ro":false,"enum":null,"open":false,"ref":null,"items":"?","type":"array"},"vmHealth":{"ro":true,"enum":null,"open":false,"ref":"?","items":null,"type":null},"bootDiagnostics":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"assignedHost":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"statuses":{"ro":false,"enum":null,"open":false,"ref":null,"items":"InstanceViewStatus","type":"array"},"patchStatus":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"isVMInStandbyPool":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"boolean"}}},"InstanceViewStatus":{"required":[],"props":{"code":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"level":{"ro":false,"enum":["Info","Warning","Error"],"open":false,"ref":null,"items":null,"type":"string"},"displayStatus":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"message":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"time":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"}}},"NetworkInterface":{"required":[],"props":{"id":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"name":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"type":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"location":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"tags":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"object"},"extendedLocation":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"properties":{"ro":false,"enum":null,"open":false,"ref":"NetworkInterfacePropertiesFormat","items":null,"type":null},"etag":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"}}},"NetworkInterfacePropertiesFormat":{"required":[],"props":{"virtualMachine":{"ro":true,"enum":null,"open":false,"ref":"?","items":null,"type":null},"networkSecurityGroup":{"ro":false,"enum":null,"open":false,"ref":"NetworkSecurityGroup","items":null,"type":null},"privateEndpoint":{"ro":true,"enum":null,"open":false,"ref":"?","items":null,"type":null},"ipConfigurations":{"ro":false,"enum":null,"open":false,"ref":null,"items":"NetworkInterfaceIPConfiguration","type":"array"},"tapConfigurations":{"ro":true,"enum":null,"open":false,"ref":null,"items":"?","type":"array"},"dnsSettings":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"macAddress":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"primary":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"boolean"},"vnetEncryptionSupported":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"boolean"},"defaultOutboundConnectivityEnabled":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"boolean"},"enableAcceleratedNetworking":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"boolean"},"disableTcpStateTracking":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"boolean"},"enableIPForwarding":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"boolean"},"hostedWorkloads":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"array"},"dscpConfiguration":{"ro":true,"enum":null,"open":false,"ref":"?","items":null,"type":null},"resourceGuid":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"provisioningState":{"ro":true,"enum":["Succeeded","Updating","Deleting","Failed"],"open":true,"ref":"?","items":null,"type":"string"},"workloadType":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"nicType":{"ro":false,"enum":["Standard","Elastic"],"open":true,"ref":null,"items":null,"type":"string"},"privateLinkService":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"migrationPhase":{"ro":false,"enum":["None","Prepare","Commit","Abort","Committed"],"open":true,"ref":null,"items":null,"type":"string"},"auxiliaryMode":{"ro":false,"enum":["None","MaxConnections","Floating","AcceleratedConnections"],"open":true,"ref":null,"items":null,"type":"string"},"auxiliarySku":{"ro":false,"enum":["None","A1","A2","A4","A8"],"open":true,"ref":null,"items":null,"type":"string"}}},"NetworkInterfaceIPConfiguration":{"required":[],"props":{"id":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"properties":{"ro":false,"enum":null,"open":false,"ref":"NetworkInterfaceIPConfigurationPropertiesFormat","items":null,"type":null},"name":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"etag":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"type":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"}}},"NetworkInterfaceIPConfigurationPropertiesFormat":{"required":[],"props":{"gatewayLoadBalancer":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"virtualNetworkTaps":{"ro":false,"enum":null,"open":false,"ref":null,"items":"?","type":"array"},"applicationGatewayBackendAddressPools":{"ro":false,"enum":null,"open":false,"ref":null,"items":"?","type":"array"},"loadBalancerBackendAddressPools":{"ro":false,"enum":null,"open":false,"ref":null,"items":"?","type":"array"},"loadBalancerInboundNatRules":{"ro":false,"enum":null,"open":false,"ref":null,"items":"?","type":"array"},"privateIPAddress":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"privateIPAddressPrefixLength":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"integer"},"privateIPAllocationMethod":{"ro":false,"enum":["Static","Dynamic"],"open":true,"ref":"?","items":null,"type":"string"},"privateIPAddressVersion":{"ro":false,"enum":["IPv4","IPv6"],"open":true,"ref":"?","items":null,"type":"string"},"subnet":{"ro":false,"enum":null,"open":false,"ref":"Subnet","items":null,"type":null},"primary":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"boolean"},"publicIPAddress":{"ro":false,"enum":null,"open":false,"ref":"PublicIPAddress","items":null,"type":null},"applicationSecurityGroups":{"ro":false,"enum":null,"open":false,"ref":null,"items":"?","type":"array"},"provisioningState":{"ro":true,"enum":["Succeeded","Updating","Deleting","Failed"],"open":true,"ref":"?","items":null,"type":"string"},"privateLinkConnectionProperties":{"ro":true,"enum":null,"open":false,"ref":"?","items":null,"type":null}}},"Subnet":{"required":[],"props":{"id":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"properties":{"ro":false,"enum":null,"open":false,"ref":"SubnetPropertiesFormat","items":null,"type":null},"name":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"etag":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"type":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"}}},"PublicIPAddress":{"required":[],"props":{"id":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"name":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"type":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"location":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"tags":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"object"},"extendedLocation":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"sku":{"ro":false,"enum":null,"open":false,"ref":"PublicIPAddressSku","items":null,"type":null},"properties":{"ro":false,"enum":null,"open":false,"ref":"PublicIPAddressPropertiesFormat","items":null,"type":null},"etag":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"zones":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"array"}}},"PublicIPAddressPropertiesFormat":{"required":[],"props":{"publicIPAllocationMethod":{"ro":false,"enum":["Static","Dynamic"],"open":true,"ref":"?","items":null,"type":"string"},"publicIPAddressVersion":{"ro":false,"enum":["IPv4","IPv6"],"open":true,"ref":"?","items":null,"type":"string"},"ipConfiguration":{"ro":true,"enum":null,"open":false,"ref":"?","items":null,"type":null},"dnsSettings":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"ddosSettings":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"ipTags":{"ro":false,"enum":null,"open":false,"ref":null,"items":"?","type":"array"},"ipAddress":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"publicIPPrefix":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"idleTimeoutInMinutes":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"integer"},"resourceGuid":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"provisioningState":{"ro":true,"enum":["Succeeded","Updating","Deleting","Failed"],"open":true,"ref":"?","items":null,"type":"string"},"servicePublicIPAddress":{"ro":false,"enum":null,"open":false,"ref":"PublicIPAddress","items":null,"type":null},"natGateway":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"migrationPhase":{"ro":false,"enum":["None","Prepare","Commit","Abort","Committed"],"open":true,"ref":null,"items":null,"type":"string"},"linkedPublicIPAddress":{"ro":false,"enum":null,"open":false,"ref":"PublicIPAddress","items":null,"type":null},"deleteOption":{"ro":false,"enum":["Delete","Detach"],"open":true,"ref":null,"items":null,"type":"string"}}},"PublicIPAddressSku":{"required":[],"props":{"name":{"ro":false,"enum":["Basic","Standard"],"open":true,"ref":null,"items":null,"type":"string"},"tier":{"ro":false,"enum":["Regional","Global"],"open":true,"ref":null,"items":null,"type":"string"}}},"VirtualNetwork":{"required":[],"props":{"id":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"name":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"type":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"location":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"tags":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"object"},"extendedLocation":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"properties":{"ro":false,"enum":null,"open":false,"ref":"VirtualNetworkPropertiesFormat","items":null,"type":null},"etag":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"}}},"VirtualNetworkPropertiesFormat":{"required":[],"props":{"addressSpace":{"ro":false,"enum":null,"open":false,"ref":"AddressSpace","items":null,"type":null},"dhcpOptions":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"flowTimeoutInMinutes":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"integer"},"subnets":{"ro":false,"enum":null,"open":false,"ref":null,"items":"Subnet","type":"array"},"virtualNetworkPeerings":{"ro":false,"enum":null,"open":false,"ref":null,"items":"?","type":"array"},"resourceGuid":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"provisioningState":{"ro":true,"enum":["Succeeded","Updating","Deleting","Failed"],"open":true,"ref":"?","items":null,"type":"string"},"enableDdosProtection":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"boolean"},"enableVmProtection":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"boolean"},"ddosProtectionPlan":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"bgpCommunities":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"encryption":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":"object"},"ipAllocations":{"ro":false,"enum":null,"open":false,"ref":null,"items":"?","type":"array"},"flowLogs":{"ro":true,"enum":null,"open":false,"ref":null,"items":"?","type":"array"},"privateEndpointVNetPolicies":{"ro":false,"enum":["Disabled","Basic"],"open":true,"ref":"?","items":null,"type":"string"}}},"AddressSpace":{"required":[],"props":{"addressPrefixes":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"array"},"ipamPoolPrefixAllocations":{"ro":false,"enum":null,"open":false,"ref":null,"items":"?","type":"array"}}},"SubnetPropertiesFormat":{"required":[],"props":{"addressPrefix":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"addressPrefixes":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"array"},"networkSecurityGroup":{"ro":false,"enum":null,"open":false,"ref":"NetworkSecurityGroup","items":null,"type":null},"routeTable":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"natGateway":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"serviceEndpoints":{"ro":false,"enum":null,"open":false,"ref":null,"items":"?","type":"array"},"serviceEndpointPolicies":{"ro":false,"enum":null,"open":false,"ref":null,"items":"?","type":"array"},"privateEndpoints":{"ro":true,"enum":null,"open":false,"ref":null,"items":"?","type":"array"},"ipConfigurations":{"ro":true,"enum":null,"open":false,"ref":null,"items":"?","type":"array"},"ipConfigurationProfiles":{"ro":true,"enum":null,"open":false,"ref":null,"items":"?","type":"array"},"ipAllocations":{"ro":false,"enum":null,"open":false,"ref":null,"items":"?","type":"array"},"resourceNavigationLinks":{"ro":true,"enum":null,"open":false,"ref":null,"items":"?","type":"array"},"serviceAssociationLinks":{"ro":true,"enum":null,"open":false,"ref":null,"items":"?","type":"array"},"delegations":{"ro":false,"enum":null,"open":false,"ref":null,"items":"?","type":"array"},"purpose":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"provisioningState":{"ro":true,"enum":["Succeeded","Updating","Deleting","Failed"],"open":true,"ref":"?","items":null,"type":"string"},"privateEndpointNetworkPolicies":{"ro":false,"enum":["Enabled","Disabled","NetworkSecurityGroupEnabled","RouteTableEnabled"],"open":true,"ref":null,"items":null,"type":"string"},"privateLinkServiceNetworkPolicies":{"ro":false,"enum":["Enabled","Disabled"],"open":true,"ref":null,"items":null,"type":"string"},"applicationGatewayIPConfigurations":{"ro":false,"enum":null,"open":false,"ref":null,"items":"?","type":"array"},"sharingScope":{"ro":false,"enum":["Tenant","DelegatedServices"],"open":true,"ref":null,"items":null,"type":"string"},"defaultOutboundAccess":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"boolean"},"ipamPoolPrefixAllocations":{"ro":false,"enum":null,"open":false,"ref":null,"items":"?","type":"array"}}},"NetworkSecurityGroup":{"required":[],"props":{"id":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"name":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"type":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"location":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"tags":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"object"},"properties":{"ro":false,"enum":null,"open":false,"ref":"NetworkSecurityGroupPropertiesFormat","items":null,"type":null},"etag":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"}}},"NetworkSecurityGroupPropertiesFormat":{"required":[],"props":{"flushConnection":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"boolean"},"securityRules":{"ro":false,"enum":null,"open":false,"ref":null,"items":"SecurityRule","type":"array"},"defaultSecurityRules":{"ro":true,"enum":null,"open":false,"ref":null,"items":"SecurityRule","type":"array"},"networkInterfaces":{"ro":true,"enum":null,"open":false,"ref":null,"items":"NetworkInterface","type":"array"},"subnets":{"ro":true,"enum":null,"open":false,"ref":null,"items":"Subnet","type":"array"},"flowLogs":{"ro":true,"enum":null,"open":false,"ref":null,"items":"?","type":"array"},"resourceGuid":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"provisioningState":{"ro":true,"enum":["Succeeded","Updating","Deleting","Failed"],"open":true,"ref":"?","items":null,"type":"string"}}},"SecurityRule":{"required":[],"props":{"id":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"properties":{"ro":false,"enum":null,"open":false,"ref":"SecurityRulePropertiesFormat","items":null,"type":null},"name":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"etag":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"type":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"}}},"SecurityRulePropertiesFormat":{"required":["access","direction","priority","protocol"],"props":{"description":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"protocol":{"ro":false,"enum":["Tcp","Udp","Icmp","Esp","*","Ah"],"open":true,"ref":null,"items":null,"type":"string"},"sourcePortRange":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"destinationPortRange":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"sourceAddressPrefix":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"sourceAddressPrefixes":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"array"},"sourceApplicationSecurityGroups":{"ro":false,"enum":null,"open":false,"ref":null,"items":"?","type":"array"},"destinationAddressPrefix":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"destinationAddressPrefixes":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"array"},"destinationApplicationSecurityGroups":{"ro":false,"enum":null,"open":false,"ref":null,"items":"?","type":"array"},"sourcePortRanges":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"array"},"destinationPortRanges":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"array"},"access":{"ro":false,"enum":["Allow","Deny"],"open":true,"ref":"?","items":null,"type":"string"},"priority":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"integer"},"direction":{"ro":false,"enum":["Inbound","Outbound"],"open":true,"ref":"?","items":null,"type":"string"},"provisioningState":{"ro":true,"enum":["Succeeded","Updating","Deleting","Failed"],"open":true,"ref":"?","items":null,"type":"string"}}},"LinuxConfiguration":{"required":[],"props":{"disablePasswordAuthentication":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"boolean"},"ssh":{"ro":false,"enum":null,"open":false,"ref":"SshConfiguration","items":null,"type":null},"provisionVMAgent":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"boolean"},"patchSettings":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":null},"enableVMAgentPlatformUpdates":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"boolean"}}},"SshConfiguration":{"required":[],"props":{"publicKeys":{"ro":false,"enum":null,"open":false,"ref":null,"items":"SshPublicKey","type":"array"}}},"SshPublicKey":{"required":[],"props":{"path":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"keyData":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"}}},"Disk":{"required":["location"],"props":{"id":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"name":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"type":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"systemData":{"ro":true,"enum":null,"open":false,"ref":"?","items":null,"type":"object"},"tags":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"object"},"location":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"properties":{"ro":false,"enum":null,"open":false,"ref":"DiskProperties","items":null,"type":"object"},"managedBy":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"managedByExtended":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"array"},"sku":{"ro":false,"enum":null,"open":false,"ref":"DiskSku","items":null,"type":"object"},"zones":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"array"},"extendedLocation":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":"object"}}},"DiskProperties":{"required":["creationData"],"props":{"timeCreated":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"osType":{"ro":false,"enum":["Windows","Linux"],"open":false,"ref":"?","items":null,"type":"string"},"hyperVGeneration":{"ro":false,"enum":["V1","V2"],"open":true,"ref":"?","items":null,"type":"string"},"purchasePlan":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":"object"},"supportedCapabilities":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":"object"},"creationData":{"ro":false,"enum":null,"open":false,"ref":"CreationData","items":null,"type":"object"},"diskSizeGB":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"integer"},"diskSizeBytes":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"integer"},"uniqueId":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"encryptionSettingsCollection":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":"object"},"provisioningState":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"diskIOPSReadWrite":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"integer"},"diskMBpsReadWrite":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"integer"},"diskIOPSReadOnly":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"integer"},"diskMBpsReadOnly":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"integer"},"diskState":{"ro":true,"enum":["Unattached","Attached","Reserved","Frozen","ActiveSAS","ActiveSASFrozen","ReadyToUpload","ActiveUpload"],"open":true,"ref":"?","items":null,"type":"string"},"encryption":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":"object"},"maxShares":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"integer"},"shareInfo":{"ro":true,"enum":null,"open":false,"ref":null,"items":"?","type":"array"},"networkAccessPolicy":{"ro":false,"enum":["AllowAll","AllowPrivate","DenyAll"],"open":true,"ref":"?","items":null,"type":"string"},"diskAccessId":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"burstingEnabledTime":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"tier":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"burstingEnabled":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"boolean"},"propertyUpdatesInProgress":{"ro":true,"enum":null,"open":false,"ref":"?","items":null,"type":"object"},"supportsHibernation":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"boolean"},"securityProfile":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":"object"},"completionPercent":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"number"},"publicNetworkAccess":{"ro":false,"enum":["Enabled","Disabled"],"open":true,"ref":"?","items":null,"type":"string"},"dataAccessAuthMode":{"ro":false,"enum":["AzureActiveDirectory","None"],"open":true,"ref":"?","items":null,"type":"string"},"optimizedForFrequentAttach":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"boolean"},"LastOwnershipUpdateTime":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"}}},"CreationData":{"required":["createOption"],"props":{"createOption":{"ro":false,"enum":["Empty","Attach","FromImage","Import","Copy","Restore","Upload","CopyStart","ImportSecure","UploadPreparedSecure","CopyFromSanSnapshot"],"open":true,"ref":"?","items":null,"type":"string"},"storageAccountId":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"imageReference":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":"object"},"galleryImageReference":{"ro":false,"enum":null,"open":false,"ref":"?","items":null,"type":"object"},"sourceUri":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"sourceResourceId":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"sourceUniqueId":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"uploadSizeBytes":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"integer"},"logicalSectorSize":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"integer"},"securityDataUri":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"performancePlus":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"boolean"},"elasticSanResourceId":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"string"},"provisionedBandwidthCopySpeed":{"ro":false,"enum":["None","Enhanced"],"open":true,"ref":"?","items":null,"type":"string"}}},"DiskSku":{"required":[],"props":{"name":{"ro":false,"enum":["Standard_LRS","Premium_LRS","StandardSSD_LRS","UltraSSD_LRS","Premium_ZRS","StandardSSD_ZRS","PremiumV2_LRS"],"open":true,"ref":"?","items":null,"type":"string"},"tier":{"ro":true,"enum":null,"open":false,"ref":null,"items":null,"type":"string"}}},"TagsObject":{"required":[],"props":{"tags":{"ro":false,"enum":null,"open":false,"ref":null,"items":null,"type":"object"}}}},"roots":{"vm":"VirtualMachine","iview":"VirtualMachineInstanceView","err":"CloudError","nsg":"NetworkSecurityGroup","pip":"PublicIPAddress","nic":"NetworkInterface","vnet":"VirtualNetwork","rg":"ResourceGroup","disk":"Disk","sub":"Subscription","loc":"Location","size":"VirtualMachineSize","tags":"TagsObject"},"ops":{"VirtualMachines_CreateOrUpdate":{"http":"PUT","path":"/subscriptions/{subscriptionId}/resourceGroups/{resourceGroupName}/providers/Microsoft.Compute/virtualMachines/{vmName}","api":"2024-07-01","query":["api-version"],"required":["api-version"]},"VirtualMachines_Delete":{"http":"DELETE","path":"/subscriptions/{subscriptionId}/resourceGroups/{resourceGroupName}/providers/Microsoft.Compute/virtualMachines/{vmName}","api":"2024-07-01","query":["forceDeletion","api-version"],"required":["api-version"]},"VirtualMachines_Get":{"http":"GET","path":"/subscriptions/{subscriptionId}/resourceGroups/{resourceGroupName}/providers/Microsoft.Compute/virtualMachines/{vmName}","api":"2024-07-01","query":["$expand","api-version"],"required":["api-version"]},"VirtualMachines_InstanceView":{"http":"GET","path":"/subscriptions/{subscriptionId}/resourceGroups/{resourceGroupName}/providers/Microsoft.Compute/virtualMachines/{vmName}/instanceView","api":"2024-07-01","query":["api-version"],"required":["api-version"]},"VirtualMachines_Deallocate":{"http":"POST","path":"/subscriptions/{subscriptionId}/resourceGroups/{resourceGroupName}/providers/Microsoft.Compute/virtualMachines/{vmName}/deallocate","api":"2024-07-01","query":["hibernate","api-version"],"required":["api-version"]},"VirtualMachines_List":{"http":"GET","path":"/subscriptions/{subscriptionId}/resourceGroups/{resourceGroupName}/providers/Microsoft.Compute/virtualMachines","api":"2024-07-01","query":["$filter","$expand","api-version"],"required":["api-version"]},"VirtualMachines_Restart":{"http":"POST","path":"/subscriptions/{subscriptionId}/resourceGroups/{resourceGroupName}/providers/Microsoft.Compute/virtualMachines/{vmName}/restart","api":"2024-07-01","query":["api-version"],"required":["api-version"]},"VirtualMachines_Start":{"http":"POST","path":"/subscriptions/{subscriptionId}/resourceGroups/{resourceGroupName}/providers/Microsoft.Compute/virtualMachines/{vmName}/start","api":"2024-07-01","query":["api-version"],"required":["api-version"]},"Disks_Get":{"http":"GET","path":"/subscriptions/{subscriptionId}/resourceGroups/{resourceGroupName}/providers/Microsoft.Compute/disks/{diskName}","api":"2024-03-02","query":["api-version"],"required":["api-version"]},"Disks_Delete":{"http":"DELETE","path":"/subscriptions/{subscriptionId}/resourceGroups/{resourceGroupName}/providers/Microsoft.Compute/disks/{diskName}","api":"2024-03-02","query":["api-version"],"required":["api-version"]},"NetworkSecurityGroups_Delete":{"http":"DELETE","path":"/subscriptions/{subscriptionId}/resourceGroups/{resourceGroupName}/providers/Microsoft.Network/networkSecurityGroups/{networkSecurityGroupName}","api":"2024-05-01","query":["api-version"],"required":["api-version"]},"NetworkSecurityGroups_Get":{"http":"GET","path":"/subscriptions/{subscriptionId}/resourceGroups/{resourceGroupName}/providers/Microsoft.Network/networkSecurityGroups/{networkSecurityGroupName}","api":"2024-05-01","query":["api-version","$expand"],"required":["api-version"]},"NetworkSecurityGroups_CreateOrUpdate":{"http":"PUT","path":"/subscriptions/{subscriptionId}/resourceGroups/{resourceGroupName}/providers/Microsoft.Network/networkSecurityGroups/{networkSecurityGroupName}","api":"2024-05-01","query":["api-version"],"required":["api-version"]},"PublicIPAddresses_Delete":{"http":"DELETE","path":"/subscriptions/{subscriptionId}/resourceGroups/{resourceGroupName}/providers/Microsoft.Network/publicIPAddresses/{publicIpAddressName}","api":"2024-05-01","query":["api-version"],"required":["api-version"]},"PublicIPAddresses_Get":{"http":"GET","path":"/subscriptions/{subscriptionId}/resourceGroups/{resourceGroupName}/providers/Microsoft.Network/publicIPAddresses/{publicIpAddressName}","api":"2024-05-01","query":["api-version","$expand"],"required":["api-version"]},"PublicIPAddresses_CreateOrUpdate":{"http":"PUT","path":"/subscriptions/{subscriptionId}/resourceGroups/{resourceGroupName}/providers/Microsoft.Network/publicIPAddresses/{publicIpAddressName}","api":"2024-05-01","query":["api-version"],"required":["api-version"]},"PublicIPAddresses_List":{"http":"GET","path":"/subscriptions/{subscriptionId}/resourceGroups/{resourceGroupName}/providers/Microsoft.Network/publicIPAddresses","api":"2024-05-01","query":["api-version"],"required":["api-version"]},"NetworkInterfaces_Delete":{"http":"DELETE","path":"/subscriptions/{subscriptionId}/resourceGroups/{resourceGroupName}/providers/Microsoft.Network/networkInterfaces/{networkInterfaceName}","api":"2024-05-01","query":["api-version"],"required":["api-version"]},"NetworkInterfaces_Get":{"http":"GET","path":"/subscriptions/{subscriptionId}/resourceGroups/{resourceGroupName}/providers/Microsoft.Network/networkInterfaces/{networkInterfaceName}","api":"2024-05-01","query":["api-version","$expand"],"required":["api-version"]},"NetworkInterfaces_CreateOrUpdate":{"http":"PUT","path":"/subscriptions/{subscriptionId}/resourceGroups/{resourceGroupName}/providers/Microsoft.Network/networkInterfaces/{networkInterfaceName}","api":"2024-05-01","query":["api-version"],"required":["api-version"]},"NetworkInterfaces_List":{"http":"GET","path":"/subscriptions/{subscriptionId}/resourceGroups/{resourceGroupName}/providers/Microsoft.Network/networkInterfaces","api":"2024-05-01","query":["api-version"],"required":["api-version"]},"VirtualNetworks_Get":{"http":"GET","path":"/subscriptions/{subscriptionId}/resourceGroups/{resourceGroupName}/providers/Microsoft.Network/virtualNetworks/{virtualNetworkName}","api":"2024-05-01","query":["api-version","$expand"],"required":["api-version"]},"VirtualNetworks_CreateOrUpdate":{"http":"PUT","path":"/subscriptions/{subscriptionId}/resourceGroups/{resourceGroupName}/providers/Microsoft.Network/virtualNetworks/{virtualNetworkName}","api":"2024-05-01","query":["api-version"],"required":["api-version"]},"ResourceGroups_CreateOrUpdate":{"http":"PUT","path":"/subscriptions/{subscriptionId}/resourcegroups/{resourceGroupName}","api":"2024-03-01","query":["api-version"],"required":["api-version"]},"ResourceGroups_Get":{"http":"GET","path":"/subscriptions/{subscriptionId}/resourcegroups/{resourceGroupName}","api":"2024-03-01","query":["api-version"],"required":["api-version"]},"Subscriptions_Get":{"http":"GET","path":"/subscriptions/{subscriptionId}","api":"2022-12-01","query":["api-version"],"required":["api-version"]},"Subscriptions_ListLocations":{"http":"GET","path":"/subscriptions/{subscriptionId}/locations","api":"2022-12-01","query":["api-version","includeExtendedLocations"],"required":["api-version"]},"VirtualMachineSizes_List":{"http":"GET","path":"/subscriptions/{subscriptionId}/providers/Microsoft.Compute/locations/{location}/vmSizes","api":"2024-07-01","query":["api-version"],"required":["api-version"]},"NetworkSecurityGroups_UpdateTags":{"http":"PATCH","path":"/subscriptions/{subscriptionId}/resourceGroups/{resourceGroupName}/providers/Microsoft.Network/networkSecurityGroups/{networkSecurityGroupName}","api":"2024-05-01","query":["api-version"],"required":["api-version"]},"NetworkSecurityGroups_List":{"http":"GET","path":"/subscriptions/{subscriptionId}/resourceGroups/{resourceGroupName}/providers/Microsoft.Network/networkSecurityGroups","api":"2024-05-01","query":["api-version"],"required":["api-version"]},"PublicIPAddresses_UpdateTags":{"http":"PATCH","path":"/subscriptions/{subscriptionId}/resourceGroups/{resourceGroupName}/providers/Microsoft.Network/publicIPAddresses/{publicIpAddressName}","api":"2024-05-01","query":["api-version"],"required":["api-version"]},"NetworkInterfaces_UpdateTags":{"http":"PATCH","path":"/subscriptions/{subscriptionId}/resourceGroups/{resourceGroupName}/providers/Microsoft.Network/networkInterfaces/{networkInterfaceName}","api":"2024-05-01","query":["api-version"],"required":["api-version"]}}}''')
REF: dict[str, Any] = SPEC["ref"]
ROOTS: dict[str, str] = SPEC["roots"]
OPS: dict[str, Any] = SPEC["ops"]

SUB = "11111111-2222-3333-4444-555555555555"
TENANT = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
CLIENT = "cccccccc-0000-0000-0000-000000000001"
SECRET = "s3cr3t~Value.for-tests-only"
RG = "lakehouse-rg"
SCOPE = "https://management.azure.com/.default"
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIDummyKeyForRequestShapeChecksOnly lakehouse"
CIDR = "203.0.113.7/32"
OWNER = {"owner": "lakehouse"}
UBUNTU_2404 = "Canonical:ubuntu-24_04-lts:server:latest"
UBUNTU_2204 = "Canonical:0001-com-ubuntu-server-jammy:22_04-lts-gen2:latest"
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
ARM, LOGIN, PRICES = "management.azure.com", "login.microsoftonline.com", "prices.azure.com"
RESULTS: list[bool] = []
VIOLATIONS: list[str] = []
FAKES: list["Fake"] = []
SHAPES: list[tuple[str, Any, bool]] = []  # (root key, JSON value, is_request)
VALUES = {"tenant_id": TENANT, "client_id": CLIENT, "client_secret": SECRET, "subscription_id": SUB,
          "resource_group": RG, "location": "eastus"}


def check(name: str, cond: Any, detail: str = "") -> bool:
    RESULTS.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'} {name}" + ("" if cond else f": {detail}"), flush=True)
    return bool(cond)


def guard_network() -> None:
    real_connect, real_getaddrinfo = socket.socket.connect, socket.getaddrinfo

    def connect(self, address):  # noqa: ANN001
        host = address[0] if isinstance(address, tuple) else str(address)
        if host not in LOOPBACK:
            VIOLATIONS.append(f"connect {address}")
            raise ConnectionRefusedError(f"blocked by verify script: {address}")
        return real_connect(self, address)

    def getaddrinfo(host, *a, **k):  # noqa: ANN001
        if host is not None and host not in LOOPBACK:
            VIOLATIONS.append(f"resolve {host}")
            raise socket.gaierror(f"blocked by verify script: {host}")
        return real_getaddrinfo(host, *a, **k)

    socket.socket.connect = connect  # type: ignore[method-assign]
    socket.getaddrinfo = getaddrinfo  # type: ignore[assignment]


# ---------------------------------------------------------------------------------------------- paths and recorded requests

def rg_path(group: str = RG) -> str:
    return f"/subscriptions/{SUB}/resourcegroups/{group}"


def res_path(ns: str, kind: str, name: str, group: str = RG) -> str:
    return f"/subscriptions/{SUB}/resourceGroups/{group}/providers/{ns}/{kind}/{name}"


def vm_path(name: str) -> str:
    return res_path("Microsoft.Compute", "virtualMachines", name)


def net_path(kind: str, name: str) -> str:
    return res_path("Microsoft.Network", kind, name)


@dataclass
class Req:
    method: str
    url: str
    host: str
    path: str
    q: dict[str, str]
    headers: httpx.Headers
    content: bytes

    @property
    def json(self) -> Any:
        return json.loads(self.content) if self.content else None

    @property
    def form(self) -> dict[str, str]:
        return {k: v[0] for k, v in urllib.parse.parse_qs(self.content.decode()).items()}

    @property
    def auth(self) -> str | None:
        return self.headers.get("authorization")

    def __str__(self) -> str:
        return f"{self.method} {self.host}{self.path}"


def arm_reqs(reqs: list[Req]) -> list[Req]:
    return [r for r in reqs if r.host == ARM]


def writes(reqs: list[Req]) -> list[Req]:
    return [r for r in arm_reqs(reqs) if r.method != "GET"]


def calls(reqs: list[Req], method: str, path: str) -> list[Req]:
    return [r for r in reqs if r.method == method and r.path.lower() == path.lower()]


# ---------------------------------------------------------------------------------------------- spec conformance

def _template_rx(template: str) -> re.Pattern[str]:
    parts = re.split(r"\{[^}]+\}", template)
    return re.compile("[^/]+".join(re.escape(p) for p in parts), re.I)


OPS_RX = [(op_id, op, _template_rx(op["path"])) for op_id, op in OPS.items()]
EXERCISED: set[str] = set()


def conform_request(req: Req) -> str | None:
    hits = [(i, op) for i, op, rx in OPS_RX if op["http"] == req.method and rx.fullmatch(req.path)]
    if len(hits) != 1:
        return f"{req}: matches {len(hits)} operations of the spec subset"
    op_id, op = hits[0]
    EXERCISED.add(op_id)
    problems = []
    if req.q.get("api-version") != op["api"]:
        problems.append(f"api-version {req.q.get('api-version')} but the spec operation is {op['api']}")
    unknown = set(req.q) - set(op["query"]) - {"$skiptoken"}  # $skiptoken: the opaque continuation token of a nextLink
    if unknown:
        problems.append(f"query parameters not in the spec: {sorted(unknown)}")
    missing = set(op["required"]) - set(req.q)
    if missing:
        problems.append(f"required query parameters missing: {sorted(missing)}")
    return f"{op_id} {req}: " + "; ".join(problems) if problems else None


def walk(schema: str, value: Any, path: str, request: bool, out: list[str]) -> None:
    s = REF.get(schema)
    if s is None:
        out.append(f"{path}: schema {schema} is not in the embedded spec slice")
        return
    if not isinstance(value, dict):
        out.append(f"{path}: expected an object for {schema}")
        return
    for k, v in value.items():
        p = s["props"].get(k)
        if p is None:
            out.append(f"{path}.{k}: not a property of {schema}")
            continue
        if request and p["ro"]:
            out.append(f"{path}.{k}: read-only in {schema}, must not be sent")
        if p["enum"] is not None and not p["open"] and isinstance(v, str) and v not in p["enum"]:
            out.append(f"{path}.{k}={v!r}: not one of {p['enum']}")
        if p["ref"] == "?" and isinstance(v, dict):
            out.append(f"{path}.{k}: nested schema missing from the embedded spec slice (regenerate it)")
        elif p["ref"] and isinstance(v, dict):
            walk(p["ref"], v, f"{path}.{k}", request, out)
        elif p["items"] and isinstance(v, list):
            for i, item in enumerate(v):
                walk(p["items"], item, f"{path}.{k}[{i}]", request, out)
    if request:
        out.extend(f"{path}: required property {r} missing from {schema}" for r in s["required"] if r not in value)


# ---------------------------------------------------------------------------------------------- the fake Azure

LOCATIONS = [
    {"id": f"/subscriptions/{SUB}/locations/eastus", "name": "eastus", "type": "Region", "displayName": "East US",
     "regionalDisplayName": "(US) East US",
     "metadata": {"regionType": "Physical", "regionCategory": "Recommended", "geographyGroup": "US", "longitude": "-79.8164",
                  "latitude": "37.3719", "physicalLocation": "Virginia", "pairedRegion": [{"name": "westus", "id": f"/subscriptions/{SUB}/locations/westus"}]}},
    {"id": f"/subscriptions/{SUB}/locations/westeurope", "name": "westeurope", "type": "Region", "displayName": "West Europe",
     "regionalDisplayName": "(Europe) West Europe",
     "metadata": {"regionType": "Physical", "regionCategory": "Recommended", "geographyGroup": "Europe", "longitude": "4.9",
                  "latitude": "52.3667", "physicalLocation": "Netherlands"}},
    {"id": f"/subscriptions/{SUB}/locations/australiacentral2", "name": "australiacentral2", "type": "Region", "displayName": "Australia Central 2",
     "regionalDisplayName": "(Asia Pacific) Australia Central 2",
     "metadata": {"regionType": "Physical", "regionCategory": "Other", "geographyGroup": "Asia Pacific"}},
    {"id": f"/subscriptions/{SUB}/locations/global", "name": "global", "type": "Region", "displayName": "Global",
     "regionalDisplayName": "Global", "metadata": {"regionType": "Logical", "regionCategory": "Other"}},
    {"id": f"/subscriptions/{SUB}/locations/unitedstates", "name": "unitedstates", "type": "Region", "displayName": "United States",
     "regionalDisplayName": "United States", "metadata": {"regionType": "Logical", "regionCategory": "Other", "geographyGroup": "US"}},
]
SIZES = [
    {"name": "Standard_B1s", "numberOfCores": 1, "osDiskSizeInMB": 1047552, "resourceDiskSizeInMB": 4096, "memoryInMB": 1024, "maxDataDiskCount": 2},
    {"name": "Standard_D4s_v5", "numberOfCores": 4, "osDiskSizeInMB": 1047552, "resourceDiskSizeInMB": 0, "memoryInMB": 16384, "maxDataDiskCount": 8},
    {"name": "Standard_D2s_v5", "numberOfCores": 2, "osDiskSizeInMB": 1047552, "resourceDiskSizeInMB": 0, "memoryInMB": 8192, "maxDataDiskCount": 4},
    {"name": "Standard_D2ps_v5", "numberOfCores": 2, "osDiskSizeInMB": 1047552, "resourceDiskSizeInMB": 0, "memoryInMB": 8192, "maxDataDiskCount": 4},
    {"name": "Standard_F2s_v2", "numberOfCores": 2, "osDiskSizeInMB": 1047552, "resourceDiskSizeInMB": 16384, "memoryInMB": 4096, "maxDataDiskCount": 4},
    {"name": "Basic_A0", "numberOfCores": 1, "osDiskSizeInMB": 1047552, "resourceDiskSizeInMB": 20480, "memoryInMB": 768, "maxDataDiskCount": 1},
]


def price_row(sku: str, price: float, *, product: str = "Virtual Machines DSv5 Series", name: str = "D2s v5", kind: str = "Consumption",
              unit: str = "1 Hour", loc: str = "eastus") -> dict[str, Any]:
    return {"currencyCode": "USD", "tierMinimumUnits": 0.0, "retailPrice": price, "unitPrice": price, "armRegionName": loc, "location": "US East",
            "effectiveStartDate": "2024-01-01T00:00:00Z", "meterId": "00000000-0000-0000-0000-000000000009", "meterName": name,
            "productId": "DZH318Z0BQPS", "skuId": "DZH318Z0BQPS/00TG", "productName": product, "skuName": name,
            "serviceName": "Virtual Machines", "serviceId": "DZH313Z7MMC8", "serviceFamily": "Compute", "unitOfMeasure": unit,
            "type": kind, "isPrimaryMeterRegion": True, "armSkuName": sku}


def price_rows(loc: str) -> list[dict[str, Any]]:
    return [
        price_row("Standard_D2s_v5", 0.096, loc=loc),
        price_row("Standard_D2s_v5", 0.188, product="Virtual Machines DSv5 Series Windows", loc=loc),
        price_row("Standard_D2s_v5", 0.0098, name="D2s v5 Spot", loc=loc),
        price_row("Standard_D2s_v5", 0.0192, name="D2s v5 Low Priority", loc=loc),
        price_row("Standard_B1s", 0.0104, product="Virtual Machines BS Series", name="B1s", loc=loc),
        price_row("Standard_D4s_v5", 0.192, name="D4s v5", loc=loc),
        price_row("Standard_D2s_v5", 0.2, name="D2s v5 duplicate meter", loc=loc),
        price_row("Standard_D2s_v5", 0.05, kind="Reservation", loc=loc),
        price_row("Standard_D2ps_v5", 0.077, name="D2ps v5", loc=loc),
        price_row("Standard_F2s_v2", 40.0, product="Virtual Machines FSv2 Series", name="F2s v2", unit="1/Month", loc=loc),
    ]


def strip_late(obj: Any) -> Any:
    """What ARM omits while a resource is still being provisioned: allocated addresses."""
    if isinstance(obj, dict):
        return {k: strip_late(v) for k, v in obj.items() if k not in ("ipAddress", "privateIPAddress")}
    if isinstance(obj, list):
        return [strip_late(v) for v in obj]
    return obj


KINDS = {"virtualmachines": ("Microsoft.Compute", "virtualMachines", "vm"), "disks": ("Microsoft.Compute", "disks", "disk"),
         "networksecuritygroups": ("Microsoft.Network", "networkSecurityGroups", "nsg"),
         "publicipaddresses": ("Microsoft.Network", "publicIPAddresses", "pip"),
         "networkinterfaces": ("Microsoft.Network", "networkInterfaces", "nic"),
         "virtualnetworks": ("Microsoft.Network", "virtualNetworks", "vnet")}


class Fake:
    """Stateful fake of the AAD token endpoint, ARM and the retail price API. Every request is recorded."""

    def __init__(self, *, group: bool = True):
        self.reqs: list[Req] = []
        self.lock = threading.Lock()
        self.res: dict[str, dict[str, Any]] = {}
        self.groups: dict[str, dict[str, Any]] = {}
        self.polls: dict[str, int] = {}
        self.power: dict[str, str | None] = {}
        self.deleting: dict[str, int] = {}
        self.tokens: list[str] = []
        self.rules: list[Callable[[Req], httpx.Response | None]] = []
        self.cascade = True  # deleting a VM removes its deleteOption=Delete NIC and OS disk
        self.vm_delete_polls = 2
        self.vm_hangs = False
        self.page_size = 2
        self.price_page_size = 5
        self.subscription = {"id": f"/subscriptions/{SUB}", "authorizationSource": "RoleBased", "subscriptionId": SUB, "tenantId": TENANT,
                             "displayName": "Contoso Dev", "state": "Enabled",
                             "subscriptionPolicies": {"locationPlacementId": "Internal_2014-09-01", "quotaId": "Internal_2014-09-01", "spendingLimit": "Off"}}
        self.next_ip = 10
        if group:
            self.groups[RG.lower()] = {"location": "eastus", "tags": dict(OWNER)}
        FAKES.append(self)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    # ---- plumbing
    def handle(self, request: httpx.Request) -> httpx.Response:
        req = Req(request.method, str(request.url), request.url.host, request.url.path, dict(request.url.params), request.headers, request.content)
        with self.lock:
            self.reqs.append(req)
        for rule in self.rules:  # outside the lock: a rule may block to hold one request while others proceed
            out = rule(req)
            if out is not None:
                return out
        with self.lock:
            if req.host == LOGIN:
                return self.token(req)
            if req.host == PRICES:
                return self.prices(req)
            if req.host == ARM:
                return self.arm(req)
            return httpx.Response(502, text=f"unexpected host {req.host}")

    def reply(self, status: int, obj: Any = None, root: str | None = None) -> httpx.Response:
        if obj is not None and root:
            SHAPES.append((root, obj, False))
        return httpx.Response(status, json=obj) if obj is not None else httpx.Response(status)

    def err(self, status: int, code: str, message: str) -> httpx.Response:
        return self.reply(status, {"error": {"code": code, "message": message}}, "err")

    @staticmethod
    def aad(status: int, error: str, number: int, text: str) -> httpx.Response:
        return httpx.Response(status, json={"error": error, "error_description": f"AADSTS{number}: {text}\r\nTrace ID: 0b0b\r\nCorrelation ID: 1c1c\r\nTimestamp: 2026-10-14 00:00:00Z",
                                            "error_codes": [number], "timestamp": "2026-10-14 00:00:00Z", "trace_id": "0b0b", "correlation_id": "1c1c"})

    # ---- AAD
    def token(self, req: Req) -> httpx.Response:
        m = re.fullmatch(r"/([^/]+)/oauth2/v2\.0/token", req.path)
        f = req.form
        if req.method != "POST" or not m or req.headers.get("content-type") != "application/x-www-form-urlencoded":
            return self.aad(400, "invalid_request", 900144, "The request body must contain the following parameter: 'grant_type'.")
        if m.group(1) != TENANT:
            return self.aad(400, "invalid_request", 90002, f"Tenant '{m.group(1)}' not found. Check to make sure you have the correct tenant ID and are signing into the correct cloud.")
        if f.get("grant_type") != "client_credentials":
            return self.aad(400, "unsupported_grant_type", 70003, "The app requested an unsupported grant type.")
        if f.get("scope") != SCOPE:
            return self.aad(400, "invalid_scope", 70011, f"The provided value for the input parameter 'scope' is not valid. The scope {f.get('scope')} is not valid.")
        if f.get("client_id") != CLIENT:
            return self.aad(400, "unauthorized_client", 700016, f"Application with identifier '{f.get('client_id')}' was not found in the directory 'Contoso'.")
        if f.get("client_secret") != SECRET:
            return self.aad(401, "invalid_client", 7000215, f"Invalid client secret provided. Ensure the secret being sent in the request is the client secret value, not the client secret ID, for a secret added to app '{CLIENT}'.")
        tok = f"tok-{len(self.tokens) + 1}"
        self.tokens.append(tok)
        return httpx.Response(200, json={"token_type": "Bearer", "expires_in": 3599, "ext_expires_in": 3599, "access_token": tok})

    # ---- prices
    def prices(self, req: Req) -> httpx.Response:
        flt = req.q.get("$filter", "")
        m = re.fullmatch(r"serviceName eq 'Virtual Machines' and armRegionName eq '([a-z0-9]+)' and priceType eq 'Consumption'", flt)
        if req.method != "GET" or req.path != "/api/retail/prices" or req.q.get("api-version") != "2023-01-01-preview" or not m:
            return httpx.Response(400, json={"Message": f"bad price query: {req.path} {req.q}"})
        rows = price_rows(m.group(1))
        start = int(req.q.get("$skip", 0))
        page = rows[start:start + self.price_page_size]
        body: dict[str, Any] = {"BillingCurrency": "USD", "CustomerEntityId": "Default", "CustomerEntityType": "Retail", "Items": page}
        if start + self.price_page_size < len(rows):
            body["NextPageLink"] = (f"https://prices.azure.com:443/api/retail/prices?api-version=2023-01-01-preview"
                                    f"&$filter={urllib.parse.quote(flt)}&$skip={start + self.price_page_size}")
        else:
            body["NextPageLink"] = None
        body["Count"] = len(page)
        return httpx.Response(200, json=body)

    # ---- ARM
    def arm(self, req: Req) -> httpx.Response:
        if req.auth not in {f"Bearer {t}" for t in self.tokens}:
            return self.err(401, "InvalidAuthenticationToken", "The access token is invalid.")
        m = re.fullmatch(r"/subscriptions/([^/]+)(/.*)?", req.path, re.I)
        if not m:
            return self.err(404, "InvalidResourceType", f"No route for {req.path}")
        sub, rest = m.group(1), m.group(2) or ""
        if sub != SUB:
            return self.err(404, "SubscriptionNotFound", f"The subscription '{sub}' could not be found.")
        if rest == "" and req.method == "GET":
            return self.reply(200, self.subscription, "sub")
        if rest == "/locations" and req.method == "GET":
            for loc in LOCATIONS:
                SHAPES.append(("loc", loc, False))
            return httpx.Response(200, json={"value": LOCATIONS})
        m = re.fullmatch(r"/providers/Microsoft\.Compute/locations/([^/]+)/vmSizes", rest, re.I)
        if m and req.method == "GET":
            for size in SIZES:
                SHAPES.append(("size", size, False))
            return httpx.Response(200, json={"value": SIZES})
        m = re.fullmatch(r"/resourcegroups/([^/]+)", rest, re.I)
        if m:
            return self.group(req, m.group(1))
        m = re.fullmatch(r"/resourcegroups/([^/]+)/providers/(Microsoft\.\w+)/(\w+)(?:/([^/]+)(?:/(\w+))?)?", rest, re.I)
        if m and m.group(3).lower() in KINDS:
            return self.resource(req, m.group(1), KINDS[m.group(3).lower()], m.group(4), m.group(5))
        return self.err(404, "InvalidResourceType", f"No route for {req.method} {req.path}")

    def group(self, req: Req, name: str) -> httpx.Response:
        body = lambda: {"id": f"/subscriptions/{SUB}/resourceGroups/{name}", "name": name, "type": "Microsoft.Resources/resourceGroups",  # noqa: E731
                        "location": self.groups[name.lower()]["location"], "tags": self.groups[name.lower()]["tags"], "properties": {"provisioningState": "Succeeded"}}
        if req.method == "PUT":
            put = req.json
            SHAPES.append(("rg", put, True))
            created = name.lower() not in self.groups
            self.groups[name.lower()] = {"location": put["location"], "tags": put.get("tags", {})}
            return self.reply(201 if created else 200, body(), "rg")
        if name.lower() not in self.groups:
            return self.err(404, "ResourceGroupNotFound", f"Resource group '{name}' could not be found.")
        return self.reply(200, body(), "rg")

    @staticmethod
    def key(kind: tuple[str, str, str], name: str, group: str = RG) -> str:
        return res_path(kind[0], kind[1], name, group).lower()

    def resource(self, req: Req, group: str, kind: tuple[str, str, str], name: str | None, tail: str | None) -> httpx.Response:
        ns, typ, root = kind
        if group.lower() not in self.groups:
            return self.err(404, "ResourceGroupNotFound", f"Resource group '{group}' could not be found.")
        if name is None:
            return self.listing(req, kind)
        key = self.key(kind, name, group)
        if req.method == "PUT":
            return self.put(req, kind, name, key)
        res = self.res.get(key)
        if res is None:
            return self.err(404, "ResourceNotFound", f"The Resource '{ns}/{typ}/{name}' under resource group '{group}' was not found. For more details please go to https://aka.ms/ARMResourceNotFoundFix")
        if req.method == "POST" and typ == "virtualMachines" and tail in ("start", "deallocate", "restart", "powerOff"):
            self.power[key] = {"start": "running", "deallocate": "deallocated", "restart": "running", "powerOff": "stopped"}[tail]
            return self.reply(202)
        if req.method == "PATCH" and typ != "virtualMachines":  # Update Tags: replaces the tag set
            patch = req.json
            SHAPES.append(("tags", patch, True))
            res["tags"] = dict(patch["tags"])
            return self.reply(200, self.view(key, root), root)
        if req.method == "DELETE":
            return self.delete(kind, key, res)
        if req.method != "GET":
            return self.err(405, "MethodNotAllowed", f"{req.method} is not allowed here")
        if typ == "virtualMachines":
            if key in self.deleting:
                if self.vm_hangs or self.deleting[key] > 0:
                    self.deleting[key] -= 1
                    return self.reply(200, self.view(key, "vm"), "vm") if tail is None else self.reply(200, self.iview(key), "iview")
                self.finish_delete(key)
                return self.err(404, "ResourceNotFound", f"The Resource '{ns}/{typ}/{name}' under resource group '{group}' was not found.")
            if tail == "instanceView":
                return self.reply(200, self.iview(key), "iview")
            out = self.view(key, "vm")
            if req.q.get("$expand") == "instanceView":
                out["properties"]["instanceView"] = self.iview(key)
                SHAPES.append(("vm", out, False))
            return self.reply(200, out, "vm")
        self.tick(key)
        return self.reply(200, self.view(key, root), root)

    def listing(self, req: Req, kind: tuple[str, str, str]) -> httpx.Response:
        prefix = res_path(kind[0], kind[1], "").lower()
        keys = sorted(k for k in self.res if k.startswith(prefix))
        items = [self.view(k, kind[2]) for k in keys]
        body: dict[str, Any] = {"value": items}
        for item in items:
            SHAPES.append((kind[2], item, False))
        if kind[1] == "virtualMachines":
            start = int(req.q.get("$skiptoken", 0))
            body["value"] = items[start:start + self.page_size]
            if start + self.page_size < len(items):
                body["nextLink"] = f"https://{ARM}{req.path}?api-version={req.q['api-version']}&$skiptoken={start + self.page_size}"
        return httpx.Response(200, json=body)

    def put(self, req: Req, kind: tuple[str, str, str], name: str, key: str) -> httpx.Response:
        ns, typ, root = kind
        body = req.json
        SHAPES.append((root, body, True))
        refs: list[str] = []
        props = body.get("properties") or {}
        if typ == "networkInterfaces":
            refs += [(props.get("networkSecurityGroup") or {}).get("id")]
            for c in props.get("ipConfigurations") or []:
                refs += [re.sub(r"/subnets/[^/]+$", "", c["properties"]["subnet"]["id"]), (c["properties"].get("publicIPAddress") or {}).get("id")]
        if typ == "virtualMachines":
            refs += [n["id"] for n in (props.get("networkProfile") or {}).get("networkInterfaces") or []]
        for ref in filter(None, refs):
            target = self.res.get(ref.lower())
            if target is None:
                return self.err(400, "InvalidResourceReference", f"Resource {ref} referenced by resource {req.path} was not found.")
            if self.polls.get(ref.lower(), 0) > 0:
                return self.err(400, "ReferencedResourceNotProvisioned", f"Cannot proceed with operation because resource {ref} is not in Succeeded state. Resource is in Updating state and the last operation that updated/is updating the resource is PutOperation.")
        created = key not in self.res
        self.create(kind, name, body, ready=False)
        return self.reply(201 if created else 200, self.view(key, root), root)

    def create(self, kind: tuple[str, str, str], name: str, body: dict[str, Any], *, ready: bool, group: str = RG,
               prov: str = "Creating", power: str | None = None) -> None:
        ns, typ, root = kind
        key = self.key(kind, name, group)
        rid = res_path(ns, typ, name, group)
        res: dict[str, Any] = {"id": rid, "name": name, "type": f"{ns}/{typ}", "location": body["location"], "tags": dict(body.get("tags") or {}),
                               "properties": copy.deepcopy(body.get("properties") or {})}
        if "sku" in body:
            res["sku"] = body["sku"]
        props = res["properties"]
        if typ == "publicIPAddresses":
            self.next_ip += 1
            props["ipAddress"] = f"20.0.0.{self.next_ip}"
        elif typ == "networkInterfaces":
            for i, c in enumerate(props.get("ipConfigurations") or []):
                self.next_ip += 1
                c["id"] = f"{rid}/ipConfigurations/{c['name']}"
                c["properties"]["privateIPAddress"] = f"10.42.0.{self.next_ip}"
        elif typ == "networkSecurityGroups":
            for rule in props.get("securityRules") or []:
                rule["id"] = f"{rid}/securityRules/{rule['name']}"
        elif typ == "virtualNetworks":
            for s in props.get("subnets") or []:
                s["id"] = f"{rid}/subnets/{s['name']}"
        elif typ == "virtualMachines":
            props.update({"vmId": "e0de9b84-a506-4b95-9623-00a425d05c90", "timeCreated": "2026-10-14T01:02:03.4567890+00:00"})
            osd = (props.get("storageProfile") or {}).get("osDisk")
            if osd is not None:
                disk_name = osd.get("name") or f"{name}_OsDisk_1"
                osd["osType"] = "Linux"
                osd["managedDisk"] = {**(osd.get("managedDisk") or {}), "id": res_path("Microsoft.Compute", "disks", disk_name, group)}
                self.create(KINDS["disks"], disk_name, {"location": body["location"], "sku": {"name": osd["managedDisk"]["storageAccountType"]},
                                                       "properties": {"diskSizeGB": osd.get("diskSizeGB", 30), "creationData": {"createOption": "FromImage"}}},
                            ready=True, group=group)
            props["provisioningState"] = prov
            self.power[key] = power
        self.res[key] = res
        self.polls[key] = 0 if ready else 2

    def view(self, key: str, root: str) -> dict[str, Any]:
        """The resource as a GET answers now. Network resources report Updating for the first GETs after a PUT, without addresses."""
        res = copy.deepcopy(self.res[key])
        if root == "vm":
            return res
        updating = self.polls.get(key, 0) > 0
        if updating:
            res = strip_late(res)
        res["properties"]["provisioningState"] = "Updating" if updating else "Succeeded"
        if root in ("nsg", "pip", "nic", "vnet"):
            res["etag"] = 'W/"00000000-0000-0000-0000-000000000000"'
        return res

    def tick(self, key: str) -> None:
        if self.polls.get(key, 0) > 0:
            self.polls[key] -= 1

    def iview(self, key: str) -> dict[str, Any]:
        prov = self.res[key]["properties"]["provisioningState"]
        statuses = [{"code": f"ProvisioningState/{prov.lower()}", "level": "Info", "displayStatus": prov}]
        if self.power.get(key):
            statuses.append({"code": f"PowerState/{self.power[key]}", "level": "Info", "displayStatus": f"VM {self.power[key]}"})
        return {"computerName": "vm", "osName": "ubuntu", "statuses": statuses}

    def delete(self, kind: tuple[str, str, str], key: str, res: dict[str, Any]) -> httpx.Response:
        ns, typ, root = kind
        if typ == "virtualMachines":
            self.res[key]["properties"]["provisioningState"] = "Deleting"
            self.deleting[key] = self.vm_delete_polls
            return self.reply(202)
        rid = res["id"].lower()
        users = [other["name"] for k, other in self.res.items() if k != key and rid in json.dumps(other).lower()
                 and other["type"] in ("Microsoft.Network/networkInterfaces", "Microsoft.Compute/virtualMachines")]
        if users and typ in ("networkSecurityGroups", "publicIPAddresses", "networkInterfaces"):
            code = {"networkSecurityGroups": "InUseNetworkSecurityGroupCannotBeDeleted", "publicIPAddresses": "PublicIPAddressCannotBeDeleted",
                    "networkInterfaces": "NicInUse"}[typ]
            return self.err(400, code, f"{res['name']} cannot be deleted because it is in use by {', '.join(users)}.")
        del self.res[key]
        return self.reply(200)

    def finish_delete(self, key: str) -> None:
        vm = self.res.pop(key)
        del self.deleting[key]
        if not self.cascade:
            return
        for n in (vm["properties"].get("networkProfile") or {}).get("networkInterfaces") or []:
            if (n.get("properties") or {}).get("deleteOption") == "Delete":
                self.res.pop(n["id"].lower(), None)
        osd = (vm["properties"].get("storageProfile") or {}).get("osDisk") or {}
        if osd.get("deleteOption") == "Delete":
            self.res.pop(osd["managedDisk"]["id"].lower(), None)

    # ---- test helpers
    def finish_vm_delete(self, name: str) -> None:
        """Let a VM that was held in Deleting finish: the next GET removes it (and cascades)."""
        with self.lock:
            self.vm_hangs = False
            self.deleting[self.key(KINDS["virtualmachines"], name)] = 0

    def vanish_vm(self, name: str) -> None:
        """The VM is deleted and cascaded away, as if a terminate had run to that point and then the process died."""
        with self.lock:
            key = self.key(KINDS["virtualmachines"], name)
            self.deleting[key] = 0
            self.finish_delete(key)

    def seed_vm(self, name: str, *, location: str = "eastus", size: str = "Standard_D2s_v5", power: str | None = "running", prov: str = "Succeeded",
                tags: dict[str, str] | None = None, public: bool = True) -> None:
        nic = net_path("networkInterfaces", f"{name}-nic")
        ipcfg: dict[str, Any] = {"name": "ipconfig1", "properties": {"primary": True, "privateIPAllocationMethod": "Dynamic",
                                                                      "subnet": {"id": net_path("virtualNetworks", "lakehouse-vnet") + "/subnets/default"}}}
        if public:
            self.create(KINDS["publicipaddresses"], f"{name}-ip", {"location": location, "sku": {"name": "Standard", "tier": "Regional"},
                                                                  "properties": {"publicIPAllocationMethod": "Static", "publicIPAddressVersion": "IPv4"}}, ready=True)
            ipcfg["properties"]["publicIPAddress"] = {"id": net_path("publicIPAddresses", f"{name}-ip")}
        self.create(KINDS["networkinterfaces"], f"{name}-nic", {"location": location, "properties": {"ipConfigurations": [ipcfg]}}, ready=True)
        self.create(KINDS["virtualmachines"], name, {
            "location": location, "tags": OWNER if tags is None else tags,
            "properties": {"hardwareProfile": {"vmSize": size},
                           "storageProfile": {"imageReference": {"publisher": "Canonical", "offer": "ubuntu-24_04-lts", "sku": "server", "version": "latest"},
                                              "osDisk": {"name": f"{name}-osdisk", "createOption": "FromImage", "diskSizeGB": 64, "deleteOption": "Delete",
                                                         "managedDisk": {"storageAccountType": "StandardSSD_LRS"}}},
                           "osProfile": {"computerName": name, "adminUsername": "ubuntu"},
                           "networkProfile": {"networkInterfaces": [{"id": nic, "properties": {"primary": True, "deleteOption": "Delete"}}]}}},
            ready=True, prov=prov, power=power)


class Refusing(httpx.BaseTransport):
    """Sends the given hosts to a loopback port nobody listens on (a genuine ECONNREFUSED); everything else goes to the fake."""

    def __init__(self, fake: Fake, hosts: set[str]):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.fake, self.hosts, self.real = fake, hosts, httpx.HTTPTransport()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.host not in self.hosts:
            return self.fake.handle(request)
        moved = httpx.Request(request.method, request.url.copy_with(scheme="http", host="127.0.0.1", port=self.port),
                              headers=request.headers, content=request.content)
        return self.real.handle_request(moved)


def provider(fake: Fake, transport: httpx.BaseTransport | None = None, **over: Any) -> azure.AzureProvider:
    return azure.AzureProvider({**VALUES, **over}, transport=transport or fake.transport())


def raises(fn: Callable[[], Any]) -> ProviderError | None:
    try:
        fn()
    except ProviderError as e:
        return e
    return None


def spec(**over: Any) -> LaunchSpec:
    base: dict[str, Any] = {"name": "lh-test-1", "region": "eastus", "machine_type": "Standard_D2s_v5", "image": None, "disk_gb": 64,
                            "ssh_public_key": KEY, "allowed_cidr": CIDR, "extra_ports": [8080, 5432, 22]}
    return LaunchSpec(**{**base, **over})


def err_rule(method: str, path_rx: str, status: int, code: str, message: str, fake: Fake, *, times: int | None = None) -> Callable[[Req], httpx.Response | None]:
    left = [times if times is not None else 10 ** 9]

    def rule(req: Req) -> httpx.Response | None:
        if req.method == method and re.fullmatch(path_rx, req.path, re.I) and left[0] > 0:
            left[0] -= 1
            return fake.err(status, code, message)
        return None
    return rule


# ---------------------------------------------------------------------------------------------- scenarios

def t_definition() -> None:
    p = azure.PROVIDER
    check("PROVIDER is AzureProvider with id azure", p is azure.AzureProvider and p.info.id == "azure")
    f = {x.key: x for x in p.info.fields}
    check("fields are tenant_id, client_id, client_secret, subscription_id, resource_group, location, in that order",
          list(f) == ["tenant_id", "client_id", "client_secret", "subscription_id", "resource_group", "location"], str(list(f)))
    check("only client_secret is secret, and it is a password field", [k for k, x in f.items() if x.secret] == ["client_secret"] and f["client_secret"].type == "password")
    check("resource_group is required with the specified help text", f["resource_group"].required and f["resource_group"].help == "Resource group; created if it does not exist")
    check("location is required, defaults to eastus, help 'Default region'", f["location"].required and f["location"].default == "eastus" and f["location"].help == "Default region")
    check("location_label is Region and kind is cloud", p.info.location_label == "Region" and p.info.kind == "cloud")
    need = ["Microsoft.Resources/subscriptions/resourceGroups/read", "Microsoft.Resources/subscriptions/resourceGroups/write",
            "Microsoft.Compute/virtualMachines/*", "Microsoft.Compute/locations/vmSizes/read", "Microsoft.Compute/virtualMachines/start/action",
            "Microsoft.Compute/virtualMachines/restart/action",
            "Microsoft.Compute/virtualMachines/deallocate/action", "Microsoft.Compute/virtualMachines/delete",
            "Microsoft.Network/virtualNetworks/*", "Microsoft.Network/networkSecurityGroups/*", "Microsoft.Network/publicIPAddresses/*",
            "Microsoft.Network/networkInterfaces/*", "Microsoft.Network/networkSecurityGroups/join/action",
            "Microsoft.Network/publicIPAddresses/join/action", "Microsoft.Network/virtualNetworks/subnets/join/action"]
    check("permissions list the RBAC actions and name the built-in roles",
          all(n in p.info.permissions for n in need) and any("Virtual Machine Contributor" in x and "Network Contributor" in x for x in p.info.permissions))
    hits: list[httpx.Request] = []
    provider(Fake(), httpx.MockTransport(lambda r: hits.append(r) or httpx.Response(500)))
    azure.AzureProvider(VALUES)
    check("constructing a provider makes no request", not hits)


def t_validate() -> None:
    fake = Fake()
    v = provider(fake).validate()
    r = fake.reqs
    check("validate ok: identity is '<displayName> (<subscription id>)'", v.ok and v.identity == f"Contoso Dev ({SUB})" and v.warnings == [], str(v))
    check("validate sends token POST, GET subscription, GET resource group, in that order",
          [(x.method, x.host, x.path) for x in r] == [("POST", LOGIN, f"/{TENANT}/oauth2/v2.0/token"), ("GET", ARM, f"/subscriptions/{SUB}"), ("GET", ARM, rg_path())], str([str(x) for x in r]))
    check("subscription GET uses api-version 2022-12-01, resource group GET 2024-03-01", r[1].q == {"api-version": "2022-12-01"} and r[2].q == {"api-version": "2024-03-01"}, f"{r[1].q} {r[2].q}")
    tok = r[0]
    check("token request: POST form with grant_type=client_credentials, client_id, client_secret, scope",
          tok.form == {"grant_type": "client_credentials", "client_id": CLIENT, "client_secret": SECRET, "scope": SCOPE}
          and tok.headers.get("content-type") == "application/x-www-form-urlencoded" and tok.auth is None and tok.url.startswith(f"https://{LOGIN}/{TENANT}/oauth2/v2.0/token"), str(tok.form))
    check("ARM calls carry 'Authorization: Bearer <issued token>'", all(x.auth == "Bearer tok-1" for x in r[1:]), str([x.auth for x in r[1:]]))

    f2 = Fake(group=False)
    v = provider(f2).validate()
    check("validate warns that the resource group will be created when it does not exist yet", v.ok and len(v.warnings) == 1 and "does not exist yet" in v.warnings[0] and "eastus" in v.warnings[0], str(v))

    f3 = Fake()
    f3.subscription = {**f3.subscription, "state": "Disabled"}
    v = provider(f3).validate()
    check("validate warns about a Disabled subscription", v.ok and any("Disabled" in w for w in v.warnings), str(v))

    f4 = Fake()
    v = provider(f4, client_secret="wrong-secret-value").validate()
    check("AADSTS7000215 (invalid secret): ok=False, names the code, says the secret is wrong, never echoes the secret",
          not v.ok and "AADSTS7000215" in v.detail and "client secret is wrong" in v.detail and "secret Value" in v.detail and "wrong-secret-value" not in v.detail and "Trace ID" not in v.detail, v.detail)
    check("a rejected token request makes no ARM call", all(x.host == LOGIN for x in f4.reqs))
    e = raises(lambda: provider(Fake(), client_secret="wrong-secret-value").regions())
    check("bad secret raises ProviderError code auth from regions()", e is not None and e.code == "auth" and "AADSTS7000215" in str(e), str(e))

    f5 = Fake()
    f5.rules.append(lambda req: Fake.aad(401, "invalid_client", 7000222, "The provided client secret keys for app are expired.") if req.host == LOGIN else None)
    v = provider(f5).validate()
    check("AADSTS7000222 (expired secret) says the secret has expired", not v.ok and "AADSTS7000222" in v.detail and "expired" in v.detail, v.detail)

    v = provider(Fake(), tenant_id="no-such-tenant.example").validate()
    check("AADSTS90002 (tenant not found) says the tenant was not found", not v.ok and "AADSTS90002" in v.detail and "tenant was not found" in v.detail, v.detail)

    v = provider(Fake(), client_id="dddddddd-0000-0000-0000-000000000009").validate()
    check("AADSTS700016 (unknown client id) says the application id was not found", not v.ok and "AADSTS700016" in v.detail and "client (application) ID was not found" in v.detail, v.detail)

    f6 = Fake()
    f6.rules.append(lambda req: Fake.aad(400, "invalid_scope", 70011, "The provided value for the input parameter 'scope' is not valid.") if req.host == LOGIN else None)
    v = provider(f6).validate()
    e6 = raises(lambda: provider(f6).regions())
    check("AADSTS70011 is reported as an invalid scope, not as a wrong secret",
          not v.ok and "AADSTS70011" in v.detail and "scope" in v.detail and "client secret is wrong" not in v.detail and e6 is not None and e6.code == "invalid", v.detail)

    f7 = Fake()
    f7.rules.append(lambda req: httpx.Response(503, text="upstream down") if req.host == LOGIN else None)
    v = provider(f7).validate()
    check("a non-JSON token endpoint failure is reported with its status", not v.ok and "503" in v.detail and "upstream down" in v.detail, v.detail)

    f8 = Fake()
    f8.rules.append(err_rule("GET", rf"/subscriptions/{SUB}", 403, "AuthorizationFailed",
                             f"The client '{CLIENT}' with object id 'o' does not have authorization to perform action 'Microsoft.Resources/subscriptions/read' over scope '/subscriptions/{SUB}' or the scope is invalid.", f8))
    f8.rules.append(err_rule("GET", re.escape(rg_path()), 403, "AuthorizationFailed", f"does not have authorization to perform action 'Microsoft.Resources/subscriptions/resourceGroups/read' over scope '{rg_path()}'", f8))
    v = provider(f8).validate()
    check("403 AuthorizationFailed on subscription and group: ok=False, ARM code, action and a role hint in the text",
          not v.ok and v.detail.startswith("AuthorizationFailed:") and "Microsoft.Resources/subscriptions/read" in v.detail and "Reader on the subscription" in v.detail, v.detail)

    f9 = Fake()
    f9.rules.append(err_rule("GET", rf"/subscriptions/{SUB}", 403, "AuthorizationFailed", "no subscription read", f9))
    v = provider(f9).validate()
    check("a role scoped to the resource group (subscription read denied, group readable) validates with an explicit warning",
          v.ok and v.identity == SUB and len(v.warnings) == 1 and "Reader on the subscription" in v.warnings[0], str(v))

    v = provider(Fake(), subscription_id="22222222-2222-2222-2222-222222222222").validate()
    check("404 SubscriptionNotFound: ok=False, ARM code, message and a check-the-id hint",
          not v.ok and v.detail.startswith("SubscriptionNotFound:") and "could not be found" in v.detail and "tenant ID is the tenant that owns" in v.detail, v.detail)

    f10 = Fake()
    v = provider(f10, subscription_id="not-a-guid").validate()
    check("a malformed subscription id fails before any request", not v.ok and "GUID" in v.detail and not f10.reqs, v.detail)
    f11 = Fake()
    v = provider(f11, client_secret="").validate()
    check("a missing client secret fails before any request", not v.ok and "Client secret is required" in v.detail and not f11.reqs, v.detail)

    f12 = Fake()
    v = provider(f12, Refusing(f12, {LOGIN})).validate()
    check("connection refused at the token endpoint: ok=False, 'cannot reach login.microsoftonline.com'", not v.ok and "cannot reach login.microsoftonline.com" in v.detail and "refused" in v.detail.lower(), v.detail)
    e = raises(lambda: provider(f12, Refusing(f12, {LOGIN})).regions())
    check("connection refused raises ProviderError code network", e is not None and e.code == "network", str(e))
    f13 = Fake()
    e = raises(lambda: provider(f13, Refusing(f13, {ARM})).regions())
    check("connection refused at ARM (token fine) raises code network naming management.azure.com", e is not None and e.code == "network" and "management.azure.com" in str(e), str(e))

    f14 = Fake()
    f14.rules.append(err_rule("GET", rf"/subscriptions/{SUB}/locations", 401, "InvalidAuthenticationToken", "The access token expired.", f14))
    e = raises(lambda: provider(f14).regions())
    check("ARM 401 maps to code auth", e is not None and e.code == "auth" and str(e).startswith("InvalidAuthenticationToken:"), str(e))
    f15 = Fake()
    f15.rules.append(err_rule("GET", rf"/subscriptions/{SUB}/locations", 403, "AuthorizationFailed", "denied", f15))
    e = raises(lambda: provider(f15).regions())
    check("ARM 403 AuthorizationFailed maps to code permission and keeps '<code>: <message>'", e is not None and e.code == "permission" and str(e).startswith("AuthorizationFailed: denied"), str(e))
    f16 = Fake()
    f16.rules.append(lambda req: f16.reply(409, {"error": {"code": "OperationNotAllowed", "message": "Operation could not be completed as it results in exceeding approved quota.",
                                                           "details": [{"code": "ErrorDetail", "message": "Current limit 4, additional 2"}]}}, "err") if req.path.endswith("/locations") else None)
    e = raises(lambda: provider(f16).regions())
    check("ARM quota error maps to code quota and includes the detail message", e is not None and e.code == "quota" and "Current limit 4" in str(e), str(e))


def t_catalog() -> None:
    fake = Fake()
    azure._price_cache.clear()
    p = provider(fake)
    regions = p.regions()
    req = arm_reqs(fake.reqs)[0]
    check("regions: GET /subscriptions/{id}/locations?api-version=2022-12-01", (req.method, req.path, req.q) == ("GET", f"/subscriptions/{SUB}/locations", {"api-version": "2022-12-01"}), str(req))
    check("regions: physical regions only, sorted by name, with display name and location",
          [(r.id, r.name, r.location) for r in regions] == [("australiacentral2", "Australia Central 2", "Asia Pacific"), ("eastus", "East US", "Virginia"), ("westeurope", "West Europe", "Netherlands")],
          str(regions))

    fake = Fake()
    p = provider(fake)
    types = p.machine_types("East US")
    sizes_req = [r for r in arm_reqs(fake.reqs)][0]
    check("machine_types: GET vmSizes for the normalised location, api-version 2024-07-01",
          sizes_req.path == f"/subscriptions/{SUB}/providers/Microsoft.Compute/locations/eastus/vmSizes" and sizes_req.q == {"api-version": "2024-07-01"}, str(sizes_req))
    by = {t.id: t for t in types}
    check("machine_types: Standard_ sizes only, Arm64 (p) and Basic excluded, sorted by vCPU then memory",
          [t.id for t in types] == ["Standard_B1s", "Standard_F2s_v2", "Standard_D2s_v5", "Standard_D4s_v5"], str([t.id for t in types]))
    d2 = by["Standard_D2s_v5"]
    check("machine_types: vcpus, memory_gb, arch, currency", (d2.vcpus, d2.memory_gb, d2.arch, d2.currency) == (2.0, 8.0, "x86_64", "USD") and by["Standard_B1s"].memory_gb == 1.0, str(d2))
    check("machine_types: temporary disk is described", by["Standard_B1s"].description == "4 GB temporary disk" and d2.description == "No temporary disk", f"{by['Standard_B1s'].description!r} {d2.description!r}")
    price_reqs = [r for r in fake.reqs if r.host == PRICES]
    expected = "serviceName eq 'Virtual Machines' and armRegionName eq 'eastus' and priceType eq 'Consumption'"
    check("prices: GET prices.azure.com/api/retail/prices with api-version 2023-01-01-preview and the documented $filter",
          price_reqs[0].method == "GET" and price_reqs[0].path == "/api/retail/prices" and price_reqs[0].q == {"api-version": "2023-01-01-preview", "$filter": expected}, str(price_reqs[0].q))
    check("prices: NextPageLink is followed until it is null (2 pages)", len(price_reqs) == 2 and price_reqs[1].q.get("$skip") == "5" and price_reqs[1].q.get("$filter") == expected, str([r.url for r in price_reqs]))
    check("prices: the price API gets no Authorization header", all(r.auth is None for r in price_reqs))
    check("prices: Linux pay-as-you-go minimum per size (Windows, Spot, Low Priority, Reservation, monthly rows ignored)",
          (d2.price_hourly, by["Standard_D4s_v5"].price_hourly, by["Standard_B1s"].price_hourly, by["Standard_F2s_v2"].price_hourly) == (0.096, 0.192, 0.0104, None),
          str([(t.id, t.price_hourly) for t in types]))
    n = len(fake.reqs)
    again = provider(fake).price_hourly("eastus", "Standard_D2s_v5")
    check("price_hourly uses the cached price list and makes no request", again == 0.096 and len(fake.reqs) == n, f"{again} {len(fake.reqs) - n}")

    fake = Fake()
    fake.rules.append(lambda req: httpx.Response(500, text="boom") if req.host == PRICES else None)
    types = provider(fake).machine_types("westeurope")
    check("a failing price lookup leaves price_hourly None and the listing intact", len(types) == 4 and all(t.price_hourly is None for t in types), str(types))
    check("price_hourly is None when the price API fails", provider(fake).price_hourly("westeurope", "Standard_D2s_v5") is None)

    fake = Fake()
    fake.rules.append(lambda req: httpx.Response(200, json={"Items": [], "NextPageLink": "https://evil.example/api/retail/prices?$skip=1"}) if req.host == PRICES else None)
    types = provider(fake).machine_types("northeurope")
    check("a NextPageLink to another host is not followed", all(t.price_hourly is None for t in types) and all(r.host in (LOGIN, ARM, PRICES) for r in fake.reqs), str([r.host for r in fake.reqs]))

    fake = Fake()
    e = raises(lambda: provider(fake).machine_types("../../x"))
    check("an invalid location name is refused before any request", e is not None and e.code == "invalid" and not fake.reqs, str(e))

    imgs = provider(Fake()).images("eastus")
    check("images: Ubuntu 24.04 (default) and 22.04 with publisher:offer:sku:version ids",
          [(i.id, i.version, i.default, i.os) for i in imgs] == [(UBUNTU_2404, "24.04", True, "ubuntu"), (UBUNTU_2204, "22.04", False, "ubuntu")], str(imgs))
    check("images: ids split into the documented Canonical image references",
          UBUNTU_2404.split(":") == ["Canonical", "ubuntu-24_04-lts", "server", "latest"] and UBUNTU_2204.split(":") == ["Canonical", "0001-com-ubuntu-server-jammy", "22_04-lts-gen2", "latest"])


def t_list() -> None:
    azure._price_cache.clear()
    fake = Fake()
    fake.seed_vm("vm-run")
    fake.seed_vm("vm-stopped", power="deallocated")
    fake.seed_vm("vm-stopping", power="deallocating")
    fake.seed_vm("vm-starting", power="starting", tags={})
    fake.seed_vm("vm-new", power=None, prov="Creating", public=False)
    fake.seed_vm("vm-del", prov="Deleting")
    fake.seed_vm("vm-eu", location="westeurope", tags={"owner": "lakehouse", "team": "data"})
    fake.seed_vm("vm-halt", power="stopped")
    p = provider(fake)
    out = p.list_instances(None)
    got = {i.name: i for i in out}
    check("list(None) returns only VMs in the configured location, sorted by name",
          [i.name for i in out] == ["vm-del", "vm-halt", "vm-new", "vm-run", "vm-starting", "vm-stopped", "vm-stopping"], str([i.name for i in out]))
    check("states: running, starting->pending, deallocating->stopping, deallocated/stopped->stopped, Deleting->terminating, creating without power->pending",
          {k: v.state for k, v in got.items()} == {"vm-run": "running", "vm-starting": "pending", "vm-stopping": "stopping", "vm-stopped": "stopped", "vm-halt": "stopped", "vm-del": "terminating", "vm-new": "pending"},
          str({k: v.state for k, v in got.items()}))
    run = got["vm-run"]
    check("public IP resolved NIC -> public IP address resource; private IP from the NIC", run.public_ip is not None and run.public_ip.startswith("20.0.0.") and (run.private_ip or "").startswith("10.42.0."), f"{run.public_ip} {run.private_ip}")
    check("a VM without a public IP has public_ip None", got["vm-new"].public_ip is None and got["vm-new"].private_ip is not None)
    check("instance fields: id=name, region, machine_type, tags, disk, image, ssh user, created_at, size and price",
          (run.id, run.region, run.machine_type, run.tags, run.disk_gb, run.image, run.ssh_user, run.created_at, run.vcpus, run.memory_gb, run.price_hourly)
          == ("vm-run", "eastus", "Standard_D2s_v5", {"owner": "lakehouse"}, 64, UBUNTU_2404, "ubuntu", "2026-10-14T01:02:03.4567890+00:00", 2.0, 8.0, 0.096), str(run))
    check("managed follows the owner=lakehouse tag", run.managed and not got["vm-starting"].managed)
    r = list(fake.reqs)
    lst = calls(r, "GET", vm_path("")[:-1])
    check("VM list: GET .../resourceGroups/{rg}/providers/Microsoft.Compute/virtualMachines?api-version=2024-07-01, nextLink followed",
          len(lst) == 4 and lst[0].q == {"api-version": "2024-07-01"} and lst[1].q.get("$skiptoken") == "2" and lst[1].q.get("api-version") == "2024-07-01", str([x.url for x in lst]))
    views = [x for x in r if x.path.endswith("/instanceView")]
    check("instance view: GET .../virtualMachines/{name}/instanceView for each listed VM (7 in eastus)", len(views) == 7 and all(x.q == {"api-version": "2024-07-01"} for x in views), str(len(views)))
    check("NICs, public IPs and NSGs are listed once each (api-version 2024-05-01), not per VM",
          len(calls(r, "GET", res_path("Microsoft.Network", "networkInterfaces", "")[:-1])) == 1 and len(calls(r, "GET", res_path("Microsoft.Network", "publicIPAddresses", "")[:-1])) == 1
          and len(calls(r, "GET", res_path("Microsoft.Network", "networkSecurityGroups", "")[:-1])) == 1)
    check("one token request serves the concurrent instance-view calls", len([x for x in r if x.host == LOGIN]) == 1 and all(x.auth == "Bearer tok-1" for x in arm_reqs(r)))
    check("VM sizes and prices are fetched once per location for vcpu/memory/price", len(calls(r, "GET", f"/subscriptions/{SUB}/providers/Microsoft.Compute/locations/eastus/vmSizes")) == 1 and len([x for x in r if x.host == PRICES]) == 2)

    check("list('*') returns every location", len(provider(fake).list_instances("*")) == 8)
    eu = provider(fake).list_instances("westeurope")
    check("list('westeurope') filters by vm.location; tags are a dict", [i.name for i in eu] == ["vm-eu"] and eu[0].tags == {"owner": "lakehouse", "team": "data"} and eu[0].region == "westeurope", str(eu))
    check("managed_only keeps only owner=lakehouse VMs", "vm-starting" not in [i.name for i in provider(fake).list_instances("*", managed_only=True)])

    missing = Fake(group=False)
    check("list in a resource group that does not exist is empty (nothing launched yet)", provider(missing).list_instances(None) == [] and len(arm_reqs(missing.reqs)) == 1)

    before = len(fake.reqs)
    g = provider(fake).get_instance("eastus", "vm-run")
    gr = [x for x in fake.reqs[before:] if x.host == ARM]
    check("get_instance: GET VM with $expand=instanceView, then the NIC by id, then the public IP by id",
          [(x.method, x.path.lower(), x.q) for x in gr][:3] == [
              ("GET", vm_path("vm-run").lower(), {"api-version": "2024-07-01", "$expand": "instanceView"}),
              ("GET", net_path("networkInterfaces", "vm-run-nic").lower(), {"api-version": "2024-05-01"}),
              ("GET", net_path("publicIPAddresses", "vm-run-ip").lower(), {"api-version": "2024-05-01"})], str([str(x) for x in gr]))
    check("get_instance returns state, public IP and price", g.state == "running" and g.public_ip == run.public_ip and g.price_hourly == 0.096, str(g))
    e = raises(lambda: provider(fake).get_instance("eastus", "nope"))
    check("get_instance of an unknown VM raises not_found with the ARM message", e is not None and e.code == "not_found" and "ResourceNotFound" in str(e), str(e))
    f2 = Fake()
    e = raises(lambda: provider(f2).get_instance("eastus", "../../x"))
    check("an instance id that is not a VM name is refused before any request", e is not None and e.code == "invalid" and not f2.reqs, str(e))

    gone = Fake()
    gone.seed_vm("a")
    gone.seed_vm("b")
    gone.rules.append(err_rule("GET", re.escape(vm_path("b") + "/instanceView"), 404, "ResourceNotFound", "deleted meanwhile", gone))
    check("a VM deleted between the list call and its instance view is dropped", [i.name for i in provider(gone).list_instances(None)] == ["a"])


def t_launch() -> list[Fake]:
    fake = Fake(group=False)
    p = provider(fake)
    inst = p.launch(spec())
    r = fake.reqs
    mut = writes(r)
    names = ["rg", "vnet", "nsg", "pip", "nic", "vm"]
    want = [("PUT", rg_path().lower()), ("PUT", net_path("virtualNetworks", "lakehouse-vnet").lower()), ("PUT", net_path("networkSecurityGroups", "lh-test-1-nsg").lower()),
            ("PUT", net_path("publicIPAddresses", "lh-test-1-ip").lower()), ("PUT", net_path("networkInterfaces", "lh-test-1-nic").lower()), ("PUT", vm_path("lh-test-1").lower())]
    check("launch writes exactly: resource group, vnet+subnet, NSG, public IP, NIC, VM, in that order",
          [(x.method, x.path.lower()) for x in mut] == want, str([str(x) for x in mut]))
    apis = [x.q.get("api-version") for x in mut]
    check("each PUT carries its api-version (groups 2024-03-01, network 2024-05-01, VM 2024-07-01)", apis == ["2024-03-01", "2024-05-01", "2024-05-01", "2024-05-01", "2024-05-01", "2024-07-01"], str(apis))
    check("every ARM request carries the bearer token; the secret appears only in the token request",
          all(x.auth == "Bearer tok-1" for x in arm_reqs(r)) and all(SECRET not in x.url for x in r) and all(SECRET not in str(x.headers) for x in r) and all(SECRET.encode() not in x.content for x in r if x.host != LOGIN))
    seq = [(x.method, x.path.lower()) for x in arm_reqs(r)]
    check("before creating anything it checks the VM name is free, then whether the group exists; the vnet is looked up before it is created",
          seq[:2] == [("GET", vm_path("lh-test-1").lower()), ("GET", rg_path().lower())]
          and seq.index(("GET", net_path("virtualNetworks", "lakehouse-vnet").lower())) < seq.index(("PUT", net_path("virtualNetworks", "lakehouse-vnet").lower())), str(seq[:6]))
    body = {n: x.json for n, x in zip(names, mut)}
    for kind, (folder, suffix) in {"nsg": ("networkSecurityGroups", "nsg"), "pip": ("publicIPAddresses", "ip"), "nic": ("networkInterfaces", "nic")}.items():
        res = net_path(folder, f"lh-test-1-{suffix}").lower()
        polls = [x for x in r if x.method == "GET" and x.path.lower() == res]
        check(f"launch waits for the {kind} to be Succeeded (polls the GET) before using it", len(polls) >= 2, str(len(polls)))
    last_vm = max(i for i, x in enumerate(r) if x.method == "PUT" and x.path.lower() == vm_path("lh-test-1").lower())
    after = r[last_vm + 1:]
    check("launch returns once the VM PUT is accepted: no VM GET or poll after it", not [x for x in after if "/virtualmachines" in x.path.lower()], str([str(x) for x in after]))
    check("resource group is created in the configured location with tag owner=lakehouse", body["rg"] == {"location": "eastus", "tags": {"owner": "lakehouse"}}, str(body["rg"]))
    vn = body["vnet"]
    check("vnet: shared 'lakehouse-vnet' with address space and one subnet 'default'",
          vn["location"] == "eastus" and vn["properties"]["addressSpace"]["addressPrefixes"] == ["10.42.0.0/16"] and [s["name"] for s in vn["properties"]["subnets"]] == ["default"]
          and vn["properties"]["subnets"][0]["properties"]["addressPrefix"] == "10.42.0.0/24", str(vn))
    rules = body["nsg"]["properties"]["securityRules"]
    check("NSG: inbound Allow Tcp rules for 22, 5432, 8080 only, priorities 1000+, source = the allowed CIDR, no Deny rule",
          [(x["properties"]["destinationPortRange"], x["properties"]["priority"], x["name"]) for x in rules] == [("22", 1000, "allow-ssh"), ("5432", 1001, "allow-tcp-5432"), ("8080", 1002, "allow-tcp-8080")]
          and all(x["properties"]["sourceAddressPrefix"] == CIDR and x["properties"]["direction"] == "Inbound" and x["properties"]["access"] == "Allow"
                  and x["properties"]["protocol"] == "Tcp" and x["properties"]["sourcePortRange"] == "*" and x["properties"]["destinationAddressPrefix"] == "*" for x in rules), str(rules))
    check("NSG, IP and NIC are tagged owner=lakehouse + lakehouse:instance=<vm> (so a later listing can sweep them); the VM carries owner only",
          all(body[k]["tags"] == {"owner": "lakehouse", "lakehouse:instance": "lh-test-1"} and body[k]["location"] == "eastus" for k in ("nsg", "pip", "nic"))
          and body["vm"]["tags"] == {"owner": "lakehouse"} and body["vm"]["location"] == "eastus", str({k: body[k]["tags"] for k in ("nsg", "pip", "nic", "vm")}))
    pip = body["pip"]
    check("public IP: Standard SKU, Static, IPv4", pip["sku"] == {"name": "Standard", "tier": "Regional"} and pip["properties"]["publicIPAllocationMethod"] == "Static" and pip["properties"]["publicIPAddressVersion"] == "IPv4", str(pip))
    subnet = net_path("virtualNetworks", "lakehouse-vnet") + "/subnets/default"
    cfg = body["nic"]["properties"]["ipConfigurations"][0]
    check("NIC: subnet default, public IP and NSG attached by resource id",
          cfg["properties"]["subnet"]["id"] == subnet and cfg["properties"]["publicIPAddress"]["id"] == net_path("publicIPAddresses", "lh-test-1-ip")
          and body["nic"]["properties"]["networkSecurityGroup"]["id"] == net_path("networkSecurityGroups", "lh-test-1-nsg") and cfg["properties"]["privateIPAllocationMethod"] == "Dynamic", str(body["nic"]))
    vp = body["vm"]["properties"]
    check("VM: size and Ubuntu 24.04 image reference (Canonical / ubuntu-24_04-lts / server / latest)",
          vp["hardwareProfile"] == {"vmSize": "Standard_D2s_v5"} and vp["storageProfile"]["imageReference"] == {"publisher": "Canonical", "offer": "ubuntu-24_04-lts", "sku": "server", "version": "latest"}, str(vp))
    check("VM OS disk: FromImage, diskSizeGB 64, deleteOption Delete, managed StandardSSD_LRS",
          {k: vp["storageProfile"]["osDisk"][k] for k in ("createOption", "diskSizeGB", "deleteOption")} == {"createOption": "FromImage", "diskSizeGB": 64, "deleteOption": "Delete"}
          and vp["storageProfile"]["osDisk"]["managedDisk"] == {"storageAccountType": "StandardSSD_LRS"}, str(vp["storageProfile"]["osDisk"]))
    check("VM osProfile: admin user ubuntu, password authentication disabled, the SSH public key at /home/ubuntu/.ssh/authorized_keys, no password",
          vp["osProfile"]["adminUsername"] == "ubuntu" and vp["osProfile"]["linuxConfiguration"] == {"disablePasswordAuthentication": True, "ssh": {"publicKeys": [{"path": "/home/ubuntu/.ssh/authorized_keys", "keyData": KEY}]}}
          and "adminPassword" not in vp["osProfile"] and vp["osProfile"]["computerName"] == "lh-test-1", str(vp["osProfile"]))
    check("VM networkProfile: the NIC with deleteOption Delete", vp["networkProfile"] == {"networkInterfaces": [{"id": net_path("networkInterfaces", "lh-test-1-nic"), "properties": {"primary": True, "deleteOption": "Delete"}}]}, str(vp["networkProfile"]))
    check("launch returns a pending Instance with the public IP read from the finished address resource, the private IP, tags, disk and image",
          (inst.id, inst.name, inst.state, inst.region, inst.machine_type, inst.tags, inst.disk_gb, inst.image, inst.ssh_user) == ("lh-test-1", "lh-test-1", "pending", "eastus", "Standard_D2s_v5", {"owner": "lakehouse"}, 64, UBUNTU_2404, "ubuntu")
          and (inst.public_ip or "").startswith("20.0.0.") and (inst.private_ip or "").startswith("10.42.0.") and inst.managed, str(inst))
    st = p.get_instance("eastus", "lh-test-1")
    check("the launched VM is then visible as pending with its public IP", st.state == "pending" and st.public_ip == inst.public_ip, str(st))

    mark = len(fake.reqs)
    p2 = provider(fake)
    p2.launch(spec(name="lh-test-2", image=UBUNTU_2204, extra_ports=[], tags={"owner": "lakehouse", "team": "data"}))
    mut2 = writes(fake.reqs[mark:])
    check("second launch is idempotent on shared infrastructure: no group or vnet PUT, only NSG, IP, NIC, VM",
          [x.path.lower() for x in mut2] == [net_path("networkSecurityGroups", "lh-test-2-nsg").lower(), net_path("publicIPAddresses", "lh-test-2-ip").lower(),
                                             net_path("networkInterfaces", "lh-test-2-nic").lower(), vm_path("lh-test-2").lower()], str([str(x) for x in mut2]))
    vm2 = mut2[-1].json
    check("22.04 image id maps to Canonical / 0001-com-ubuntu-server-jammy / 22_04-lts-gen2; extra tags are kept and owner added",
          vm2["properties"]["storageProfile"]["imageReference"] == {"publisher": "Canonical", "offer": "0001-com-ubuntu-server-jammy", "sku": "22_04-lts-gen2", "version": "latest"}
          and vm2["tags"] == {"owner": "lakehouse", "team": "data"} and [x["properties"]["destinationPortRange"] for x in mut2[0].json["properties"]["securityRules"]] == ["22"], str(vm2["tags"]))

    mark = len(fake.reqs)
    e = raises(lambda: provider(fake).launch(spec()))
    check("launching a name that already exists is refused before any write", e is not None and e.code == "invalid" and "already exists" in str(e) and not writes(fake.reqs[mark:]), str(e))
    for bad, why in (("bad-", "ends with a hyphen"), ("-bad", "starts with a hyphen"), ("a b", "has a space")):
        f2 = Fake()
        e = raises(lambda bad=bad: provider(f2).launch(spec(name=bad)))
        check(f"an invalid VM name ({why}) is refused before any request", e is not None and e.code == "invalid" and not f2.reqs, str(e))
    f2 = Fake()
    e = raises(lambda: provider(f2).launch(spec(image="Canonical:ubuntu")))
    check("an image id that is not publisher:offer:sku:version is refused before any request", e is not None and e.code == "invalid" and not f2.reqs, str(e))

    f3 = Fake()
    p3 = provider(f3)
    p3.launch(spec(name="eu-1"))
    mark = len(f3.reqs)
    p3.launch(spec(name="eu-2", region="westeurope"))
    mut3 = writes(f3.reqs[mark:])
    nic3 = mut3[-2].json["properties"]["ipConfigurations"][0]["properties"]["subnet"]["id"]
    check("a launch in another region than the existing vnet uses a '-<location>' sibling vnet (a NIC must sit in its subnet's region)",
          mut3[0].path.lower() == net_path("virtualNetworks", "lakehouse-vnet-westeurope").lower() and mut3[0].json["location"] == "westeurope"
          and nic3 == net_path("virtualNetworks", "lakehouse-vnet-westeurope") + "/subnets/default", f"{mut3[0].path} {nic3}")

    f4 = Fake()
    f4.rules.append(err_rule("PUT", re.escape(vm_path("lh-q")), 409, "QuotaExceeded", "Operation could not be completed as it results in exceeding approved Total Regional Cores quota.", f4))
    e = raises(lambda: provider(f4).launch(spec(name="lh-q")))
    dels = [x.path.lower() for x in f4.reqs if x.method == "DELETE"]
    check("a rejected VM PUT surfaces the ARM code and message (code quota) and says what was cleaned up",
          e is not None and e.code == "quota" and "QuotaExceeded:" in str(e) and "removed" in str(e), str(e))
    check("a rejected launch deletes the NIC, then the public IP, then the NSG, and nothing else",
          dels == [net_path("networkInterfaces", "lh-q-nic").lower(), net_path("publicIPAddresses", "lh-q-ip").lower(), net_path("networkSecurityGroups", "lh-q-nsg").lower()]
          and not [k for k in f4.res if "lh-q" in k], str(dels))
    f5 = Fake()
    f5.rules.append(err_rule("PUT", re.escape(vm_path("lh-r")), 400, "InvalidParameter", "The VM size is not available.", f5))
    f5.rules.append(err_rule("DELETE", re.escape(net_path("networkSecurityGroups", "lh-r-nsg")), 403, "AuthorizationFailed", "no delete on NSG", f5))
    e = raises(lambda: provider(f5).launch(spec(name="lh-r")))
    check("when rollback cannot remove something the error names it and the reason",
          e is not None and "InvalidParameter:" in str(e) and "network security group lh-r-nsg" in str(e) and "AuthorizationFailed" in str(e) and "Could not remove" in str(e), str(e))
    f6 = Fake()
    f6.rules.append(err_rule("PUT", re.escape(net_path("virtualNetworks", "lakehouse-vnet")), 403, "AuthorizationFailed", "no vnet write", f6))
    e = raises(lambda: provider(f6).launch(spec(name="lh-v")))
    check("a failure before any per-instance resource exists is raised unchanged", e is not None and e.code == "permission" and str(e).startswith("AuthorizationFailed:") and not [x for x in f6.reqs if x.method == "DELETE"], str(e))
    return [fake]


def t_power() -> None:
    fake = Fake()
    fake.seed_vm("vm-x")
    p = provider(fake)
    p.start("eastus", "vm-x")
    p.stop("eastus", "vm-x")
    p.reboot("eastus", "vm-x")
    posts = [(x.method, x.path, x.q, x.auth) for x in arm_reqs(fake.reqs) if x.method == "POST"]
    base = vm_path("vm-x")
    check("start, stop and reboot POST /start, /deallocate and /restart with api-version 2024-07-01 and the bearer token",
          posts == [("POST", f"{base}/start", {"api-version": "2024-07-01"}, "Bearer tok-1"), ("POST", f"{base}/deallocate", {"api-version": "2024-07-01"}, "Bearer tok-1"),
                    ("POST", f"{base}/restart", {"api-version": "2024-07-01"}, "Bearer tok-1")], str(posts))
    check("stop deallocates (compute billing stops) and never powers off", not [x for x in fake.reqs if "powerOff" in x.path])
    e = raises(lambda: provider(fake).stop("eastus", "missing"))
    check("power action on an unknown VM raises not_found", e is not None and e.code == "not_found", str(e))
    f2 = Fake()
    f2.rules.append(err_rule("POST", re.escape(vm_path("vm-y") + "/start"), 409, "OperationNotAllowed", "Operation 'start' is not allowed on VM 'vm-y' since it is being deleted.", f2))
    f2.seed_vm("vm-y")
    e = raises(lambda: provider(f2).start("eastus", "vm-y"))
    check("an ARM refusal of a power action carries its code and message", e is not None and e.code == "invalid" and "OperationNotAllowed:" in str(e) and "being deleted" in str(e), str(e))


def launched(fake: Fake, name: str = "lh-t") -> azure.AzureProvider:
    p = provider(fake)
    p.launch(spec(name=name, extra_ports=[]))
    return p


def t_terminate() -> None:
    fake = Fake(group=False)
    p = launched(fake)
    mark = len(fake.reqs)
    p.terminate("eastus", "lh-t")
    r = fake.reqs[mark:]
    seq = [(x.method, x.path.lower()) for x in arm_reqs(r)]
    dels = [x for x in arm_reqs(r) if x.method == "DELETE"]
    check("terminate reads the VM and its NIC first, then DELETEs the VM (api-version 2024-07-01)",
          seq[:3] == [("GET", vm_path("lh-t").lower()), ("GET", net_path("networkInterfaces", "lh-t-nic").lower()), ("DELETE", vm_path("lh-t").lower())] and dels[0].q == {"api-version": "2024-07-01"}, str(seq[:4]))
    check("it polls the VM until it is gone, then deletes the public IP and then the NSG (2024-05-01)",
          [x.path.lower() for x in dels] == [vm_path("lh-t").lower(), net_path("publicIPAddresses", "lh-t-ip").lower(), net_path("networkSecurityGroups", "lh-t-nsg").lower()]
          and dels[1].q == {"api-version": "2024-05-01"} and len(calls(r, "GET", vm_path("lh-t"))) >= 4, str([str(x) for x in dels]))
    check("the NIC and OS disk are not deleted by hand: they leave with the VM (deleteOption Delete) and the script checks they are gone",
          not [x for x in dels if "/networkinterfaces/" in x.path.lower() or "/disks/" in x.path.lower()]
          and calls(r, "GET", res_path("Microsoft.Compute", "disks", "lh-t-osdisk")) and calls(r, "GET", net_path("networkInterfaces", "lh-t-nic")))
    check("afterwards nothing of the instance is left, the shared vnet and the group stay",
          not [k for k in fake.res if "lh-t" in k] and any("lakehouse-vnet" in k for k in fake.res) and RG.lower() in fake.groups, str(sorted(fake.res)))
    order_ok = [i for i, x in enumerate(seq) if x == ("DELETE", vm_path("lh-t").lower())][0] < [i for i, x in enumerate(seq) if x[0] == "DELETE" and "publicipaddresses" in x[1]][0]
    check("the public IP is only deleted after the VM is gone", order_ok)

    f2 = Fake(group=False)
    p2 = launched(f2)
    f2.rules.append(err_rule("DELETE", re.escape(net_path("publicIPAddresses", "lh-t-ip")), 400, "PublicIPAddressCannotBeDeleted", "still allocated to a NIC", f2, times=2))
    p2.terminate("eastus", "lh-t")
    check("an 'in use' answer for the public IP is retried until it can be deleted", len(calls(f2.reqs, "DELETE", net_path("publicIPAddresses", "lh-t-ip"))) == 3 and not [k for k in f2.res if "lh-t" in k])

    f3 = Fake(group=False)
    p3 = launched(f3)
    f3.rules.append(err_rule("DELETE", re.escape(net_path("networkSecurityGroups", "lh-t-nsg")), 403, "AuthorizationFailed", "no delete on NSG", f3))
    e = raises(lambda: p3.terminate("eastus", "lh-t"))
    check("leftovers are reported truthfully: VM deleted, NSG named with the ARM code, public IP gone",
          e is not None and "was deleted" in str(e) and "network security group lh-t-nsg" in str(e) and "AuthorizationFailed" in str(e) and "public IP" not in str(e)
          and vm_path("lh-t").lower() not in f3.res and net_path("networkSecurityGroups", "lh-t-nsg").lower() in f3.res, str(e))

    f4 = Fake(group=False)
    p4 = launched(f4)
    f4.res[net_path("publicIPAddresses", "lh-t-ip").lower()]["tags"] = {}
    p4.terminate("eastus", "lh-t")
    check("a public IP without the owner=lakehouse tag is not ours and is left alone",
          not calls(f4.reqs, "DELETE", net_path("publicIPAddresses", "lh-t-ip")) and net_path("publicIPAddresses", "lh-t-ip").lower() in f4.res)

    f5 = Fake(group=False)
    p5 = launched(f5)
    f5.cascade = False
    p5.terminate("eastus", "lh-t")
    check("if Azure did not cascade the NIC and OS disk, they are deleted explicitly after the wait",
          len(calls(f5.reqs, "DELETE", net_path("networkInterfaces", "lh-t-nic"))) == 1 and len(calls(f5.reqs, "DELETE", res_path("Microsoft.Compute", "disks", "lh-t-osdisk"))) == 1
          and calls(f5.reqs, "DELETE", res_path("Microsoft.Compute", "disks", "lh-t-osdisk"))[0].q == {"api-version": "2024-03-02"} and not [k for k in f5.res if "lh-t" in k], str(sorted(f5.res)))

    f7 = Fake()
    e = raises(lambda: provider(f7).terminate("eastus", "ghost"))
    check("terminating an unknown VM raises not_found and deletes nothing", e is not None and e.code == "not_found" and not [x for x in f7.reqs if x.method == "DELETE"], str(e))


class Capture(logging.Handler):
    """Collects the provider's warnings so a scenario can read what was logged."""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


def drain(timeout: float = 15.0) -> None:
    """Wait for the cleanup threads the provider started."""
    for t in list(threading.enumerate()):
        if t.name.startswith("azure-cleanup-"):
            t.join(timeout)


def workers() -> list[str]:
    return [t.name for t in threading.enumerate() if t.name.startswith("azure-cleanup-")]


def deletes(fake: Fake) -> list[str]:
    return [x.path.lower() for x in fake.reqs if x.method == "DELETE"]


def terminate_within(p: azure.AzureProvider, budget: float) -> tuple[ProviderError | None, float]:
    """terminate("lh-t") with azure.SYNC_BUDGET set to `budget`: (the error it raised, seconds it took)."""
    saved, azure.SYNC_BUDGET = azure.SYNC_BUDGET, budget
    started = time.monotonic()
    try:
        return raises(lambda: p.terminate("eastus", "lh-t")), time.monotonic() - started
    finally:
        azure.SYNC_BUDGET = saved


def t_cleanup() -> None:
    nic, pip, nsg, vm = (net_path("networkInterfaces", "lh-t-nic").lower(), net_path("publicIPAddresses", "lh-t-ip").lower(),
                         net_path("networkSecurityGroups", "lh-t-nsg").lower(), vm_path("lh-t").lower())
    left = lambda f: [k for k in f.res if "lh-t" in k]  # noqa: E731

    # A: the VM is still Deleting when the budget runs out
    f1 = Fake(group=False)
    p1 = launched(f1)
    f1.vm_hangs = True
    err, took = terminate_within(p1, 0.3)
    check("terminate returns normally, in about SYNC_BUDGET, when the VM is still deleting", err is None and 0.25 <= took < 2.0, f"{err} {took:.2f}s")
    check("the instance then reads 'terminating'", provider(f1).get_instance("eastus", "lh-t").state == "terminating")
    check("inside the budget only the VM was deleted; a cleanup thread is waiting for it", deletes(f1) == [vm] and workers() == ["azure-cleanup-lh-t"], f"{deletes(f1)} {workers()}")
    e = raises(lambda: provider(f1).launch(spec(name="lh-t")))
    check("while that thread works the same VM name cannot be launched again", e is not None and "being launched or cleaned up" in str(e), str(e))
    f1.finish_vm_delete("lh-t")
    drain()
    check("once the VM is gone the thread deletes the public IP and then the NSG, and nothing is left or claimed",
          deletes(f1) == [vm, pip, nsg] and not left(f1) and not workers() and not azure._busy, f"{deletes(f1)} {sorted(left(f1))} {workers()}")

    # B: the VM is gone inside the budget but the NSG is still 'in use' when the budget ends
    f2 = Fake(group=False)
    p2 = launched(f2)
    f2.rules.append(err_rule("DELETE", re.escape(net_path("networkSecurityGroups", "lh-t-nsg")), 400, "InUseNetworkSecurityGroupCannotBeDeleted", "still in use", f2, times=80))
    err, took = terminate_within(p2, 0.1)
    still_there = nsg in f2.res
    drain()
    check("a budget that ends while a leftover is still draining returns normally and leaves the rest to the thread, which removes it",
          err is None and still_there and not left(f2) and not workers(), f"{err} still_there={still_there} {sorted(left(f2))}")

    # C: the thread cannot remove anything: logged without the secret, tagged on each resource
    lg = logging.getLogger("lakehouse.cloud")
    cap = Capture()
    lg.addHandler(cap)
    lg.setLevel(logging.WARNING)
    try:
        f3 = Fake(group=False)
        p3 = launched(f3)
        f3.cascade = False
        f3.vm_hangs = True
        for kind, name in (("networkInterfaces", "lh-t-nic"), ("publicIPAddresses", "lh-t-ip"), ("networkSecurityGroups", "lh-t-nsg")):
            f3.rules.append(err_rule("DELETE", re.escape(net_path(kind, name)), 403, "AuthorizationFailed", f"no delete on {name} (key {SECRET})", f3))
        terminate_within(p3, 0.2)
        f3.finish_vm_delete("lh-t")
        drain()
    finally:
        lg.removeHandler(cap)
        lg.setLevel(logging.CRITICAL)
    tagged = {k: f3.res[k]["tags"] for k in (nic, pip, nsg) if k in f3.res}
    check("what the thread cannot remove stays, tagged lakehouse:cleanup-error with the ARM code, keeping its other tags",
          len(tagged) == 3 and all("AuthorizationFailed" in t.get("lakehouse:cleanup-error", "") and t.get("owner") == "lakehouse" and t.get("lakehouse:instance") == "lh-t" for t in tagged.values()), str(tagged))
    check("the secret is in neither the tags nor the log lines (redacted to ***)",
          all(SECRET not in t.get("lakehouse:cleanup-error", "") for t in tagged.values()) and "***" in tagged[nsg]["lakehouse:cleanup-error"]
          and cap.lines and all(SECRET not in line for line in cap.lines), str(cap.lines[:3]))
    check("each failure was logged once as a warning naming the resource", len([x for x in cap.lines if "left" in x]) == 3 and any("network security group lh-t-nsg" in x for x in cap.lines), str(cap.lines))
    patches = [x for x in f3.reqs if x.method == "PATCH"]
    check("the tags are written with PATCH {tags: {...}} (Update Tags, 2024-05-01) on the NIC, public IP and NSG",
          sorted(x.path.lower() for x in patches) == sorted([nic, pip, nsg]) and all(x.q == {"api-version": "2024-05-01"} and set(x.json) == {"tags"} for x in patches), str([str(x) for x in patches]))
    before = len(deletes(f3))
    provider(f3).list_instances(None)
    drain()
    check("a listing does not retry resources already tagged with a cleanup error", len(deletes(f3)) == before and not workers())

    # D1: the process died after the VM was gone; a listing sweeps what is orphaned and nothing else
    f4 = Fake(group=False)
    launched(f4, "lh-orph")
    launched(f4, "lh-live")
    f4.vanish_vm("lh-orph")
    f4.create(KINDS["networksecuritygroups"], "shared-nsg", {"location": "eastus", "tags": OWNER, "properties": {"securityRules": []}}, ready=True)
    f4.create(KINDS["networksecuritygroups"], "errored-nsg", {"location": "eastus", "properties": {"securityRules": []},
                                                              "tags": {**OWNER, "lakehouse:instance": "lh-gone", "lakehouse:cleanup-error": "earlier failure"}}, ready=True)
    mark = len(f4.reqs)
    out = provider(f4).list_instances(None)
    drain()
    swept = [x.path.lower() for x in f4.reqs[mark:] if x.method == "DELETE"]
    check("a listing sweeps the public IP and NSG of a VM that no longer exists, public IP first, after re-checking the VM is gone",
          swept == [net_path("publicIPAddresses", "lh-orph-ip").lower(), net_path("networkSecurityGroups", "lh-orph-nsg").lower()]
          and calls(f4.reqs[mark:], "GET", vm_path("lh-orph")), f"{swept}")
    keep = [net_path("networkSecurityGroups", "lh-live-nsg"), net_path("publicIPAddresses", "lh-live-ip"), net_path("networkInterfaces", "lh-live-nic"),
            net_path("networkSecurityGroups", "shared-nsg"), net_path("networkSecurityGroups", "errored-nsg")]
    check("it leaves a live VM's resources, resources without the instance tag, and ones carrying a cleanup error",
          [i.name for i in out] == ["lh-live"] and all(k.lower() in f4.res for k in keep), str(sorted(f4.res)))

    # D2: the thread gave up waiting for the VM; once the VM is gone a listing finishes the job
    saved = azure.VM_DELETE_TIMEOUT
    azure.VM_DELETE_TIMEOUT = 0.2
    lg.addHandler(cap)
    lg.setLevel(logging.WARNING)
    cap.lines.clear()
    try:
        f5 = Fake(group=False)
        p5 = launched(f5)
        f5.vm_hangs = True
        terminate_within(p5, 0.1)
        drain()
    finally:
        azure.VM_DELETE_TIMEOUT = saved
        lg.removeHandler(cap)
        lg.setLevel(logging.CRITICAL)
    check("a VM still deleting after the thread's own wait is logged, and nothing but the VM was deleted",
          any("still deleting" in x for x in cap.lines) and deletes(f5) == [vm], f"{cap.lines} {deletes(f5)}")
    f5.vanish_vm("lh-t")
    mark = len(f5.reqs)
    provider(f5).list_instances(None)
    drain()
    swept = [x.path.lower() for x in f5.reqs[mark:] if x.method == "DELETE"]
    check("when that VM later disappears, the next listing sweeps its public IP and NSG", swept == [pip, nsg] and not left(f5), f"{swept} {sorted(left(f5))}")

    # E: a launch in flight in this process is not an orphan
    f6 = Fake(group=False)
    reached, go = threading.Event(), threading.Event()

    def hold(req: Req) -> httpx.Response | None:
        if req.method == "PUT" and req.path.lower() == net_path("networkInterfaces", "lh-fly-nic").lower():
            reached.set()
            go.wait(10)
        return None
    f6.rules.append(hold)
    result: list[Any] = []

    def run() -> None:
        try:
            result.append(provider(f6).launch(spec(name="lh-fly")))
        except Exception as e:  # noqa: BLE001
            result.append(e)
    t = threading.Thread(target=run)
    t.start()
    reached.wait(10)
    mid = provider(f6).list_instances(None)
    drain()
    swept = deletes(f6)
    go.set()
    t.join(10)
    check("a listing during a launch (NSG and public IP exist, VM not yet) neither sweeps them nor breaks the launch",
          mid == [] and not swept and len(result) == 1 and isinstance(result[0], Instance) and result[0].name == "lh-fly"
          and not workers() and not azure._busy, f"{mid} {swept} {result}")


# ---------------------------------------------------------------------------------------------- global checks

def global_checks() -> None:
    reqs = [r for f in FAKES for r in f.reqs]
    hosts = {r.host for r in reqs}
    check("only login.microsoftonline.com, management.azure.com and prices.azure.com were addressed, always over https", hosts == {LOGIN, ARM, PRICES} and all(r.url.startswith("https://") for r in reqs), str(hosts))
    check("no request left the machine", not VIOLATIONS, str(VIOLATIONS))
    check("no cleanup thread or VM-name claim outlives the run", not workers() and not azure._busy, f"{workers()} {azure._busy}")
    toks = [r for r in reqs if r.host == LOGIN]
    check("every token request is a form POST with grant_type, client_id, client_secret and scope and no Authorization header",
          all(r.method == "POST" and set(r.form) == {"grant_type", "client_id", "client_secret", "scope"} and r.auth is None for r in toks))
    check("every ARM request carries an Authorization: Bearer header", all((r.auth or "").startswith("Bearer tok-") for r in arm_reqs(reqs)))
    check("the client secret appears in no URL and no header, and in no body but the token request",
          all(SECRET not in r.url and SECRET not in json.dumps(dict(r.headers)) for r in reqs) and all(SECRET.encode() not in r.content for r in reqs if r.host != LOGIN))
    bad = [m for r in arm_reqs(reqs) if (m := conform_request(r))]
    check(f"all {len(arm_reqs(reqs))} ARM requests match an operation of the Azure REST spec with the right api-version and declared query parameters", not bad, "; ".join(sorted(set(bad))[:6]))
    unexercised = sorted(set(OPS) - EXERCISED)
    check(f"every spec operation the provider uses ({len(OPS)}) was exercised", not unexercised, str(unexercised))
    problems: list[str] = []
    requests = [(root, v) for root, v, is_req in SHAPES if is_req]
    for root, body in requests:
        walk(ROOTS[root], body, root, True, problems)
    check(f"all {len(requests)} request bodies use only writable spec properties, valid enum values, and carry the spec's required ones", not problems, "; ".join(sorted(set(problems))[:6]))
    responses = [(root, v) for root, v, is_req in SHAPES if not is_req]
    drift: list[str] = []
    for root, body in responses:
        walk(ROOTS[root], body, root, False, drift)
    check(f"all {len(responses)} responses the fake returned use property names defined by the spec (the fake does not invent fields)", not drift, "; ".join(sorted(set(drift))[:6]))


def main() -> int:
    guard_network()
    azure.POLL_SECONDS = 0.002
    azure.PROVISION_TIMEOUT = 5.0
    azure.CASCADE_TIMEOUT = 0.05
    azure.CLEANUP_TIMEOUT = 0.5
    azure.VM_DELETE_TIMEOUT = 5.0
    azure.SYNC_BUDGET = 2.0
    azure.REAP_SECONDS = 5.0
    logging.getLogger("lakehouse.cloud").setLevel(logging.CRITICAL)  # the injected price-API failures are logged by the provider on purpose
    for scenario in (t_definition, t_validate, t_catalog, t_list, t_launch, t_power, t_terminate, t_cleanup):
        print(f"-- {scenario.__name__[2:]}", flush=True)
        try:
            scenario()
        except Exception as e:  # noqa: BLE001 - a scenario that dies is a failure, and the rest still run
            check(f"{scenario.__name__[2:]} ran to completion", False, f"{type(e).__name__}: {str(e)[:300]}")
    print("-- global", flush=True)
    global_checks()
    failed = RESULTS.count(False)
    print(f"{len(RESULTS) - failed} passed, {failed} failed ({sum(len(f.reqs) for f in FAKES)} recorded requests)", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
