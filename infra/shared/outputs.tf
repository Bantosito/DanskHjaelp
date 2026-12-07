output "container_app_environment_id" {
  value = azurerm_container_app_environment.main.id
}

output "registry_id" {
  value = azurerm_container_registry.main.id
}

output "registry_name" {
  value = azurerm_container_registry.main.name
}

output "registry_login_server" {
  value = azurerm_container_registry.main.login_server
}

output "location" {
  value = var.location
}
