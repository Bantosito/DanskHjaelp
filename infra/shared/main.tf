data "azurerm_resource_group" "shared" {
  name = "rg-danskhjaelp-shared"
}

locals {
  resource_group_name = data.azurerm_resource_group.shared.name
  location            = var.location
}

# Registry names are global across Azure, so they need a unique suffix.
# A new region gets a new suffix: Azure keeps a deleted or failed resource's name tied to its old
# region for a while, so the same name can't be reused right away.
resource "random_string" "suffix" {
  length  = 6
  upper   = false
  special = false

  keepers = {
    location = var.location
  }
}

# Network for the Container Apps environment.
resource "azurerm_virtual_network" "main" {
  name                = "vnet-danskhjaelp"
  resource_group_name = local.resource_group_name
  location            = local.location
  address_space       = ["10.20.0.0/16"]
}

resource "azurerm_subnet" "apps" {
  name                 = "snet-apps"
  resource_group_name  = local.resource_group_name
  virtual_network_name = azurerm_virtual_network.main.name
  address_prefixes     = ["10.20.0.0/23"]

  delegation {
    name = "container-apps"

    service_delegation {
      name    = "Microsoft.App/environments"
      actions = ["Microsoft.Network/virtualNetworks/subnets/join/action"]
    }
  }

  lifecycle {
    # A subnet lives inside the VNet, so a new VNet needs new subnets. Its ID doesn't include the
    # region, so Terraform wouldn't notice on its own.
    replace_triggered_by = [azurerm_virtual_network.main.id]
  }
}

# Images
resource "azurerm_container_registry" "main" {
  name                = "crdanskhjaelp${random_string.suffix.result}"
  resource_group_name = local.resource_group_name
  location            = local.location
  sku                 = "Basic"
  admin_enabled       = false
}

# Logs, capped so a logging loop can't run up a bill.
resource "azurerm_log_analytics_workspace" "main" {
  name                = "log-danskhjaelp-${random_string.suffix.result}"
  resource_group_name = local.resource_group_name
  location            = local.location
  sku                 = "PerGB2018"
  retention_in_days   = 30
  daily_quota_gb      = 0.5
}

# Where the apps and jobs run. A consumption-only environment has no base fee.
# It runs on Azure's own network: the database is Neon, reached over the internet, so a network
# of my own only added a load balancer and a public IP to pay for.
resource "azurerm_container_app_environment" "main" {
  name                       = "cae-danskhjaelp-managed"
  resource_group_name        = local.resource_group_name
  location                   = local.location
  log_analytics_workspace_id = azurerm_log_analytics_workspace.main.id

  workload_profile {
    name                  = "Consumption"
    workload_profile_type = "Consumption"
  }
}

# The old environment, inside my own network (needed for Azure Postgres, which is gone). The app
# stack moves the bot out of it first; the next change deletes it with the network.
moved {
  from = azurerm_container_app_environment.main
  to   = azurerm_container_app_environment.legacy
}

resource "azurerm_container_app_environment" "legacy" {
  name                       = "cae-danskhjaelp"
  resource_group_name        = local.resource_group_name
  location                   = local.location
  log_analytics_workspace_id = azurerm_log_analytics_workspace.main.id
  infrastructure_subnet_id   = azurerm_subnet.apps.id

  workload_profile {
    name                  = "Consumption"
    workload_profile_type = "Consumption"
  }
}
