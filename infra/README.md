# Infrastructure

Three Terraform stacks with separate state, so a bad app change can't touch the database server.

| Stack | Holds | Applied by |
|---|---|---|
| `bootstrap` | State storage, GitHub sign-in identities, resource groups, budget | Me, locally, rarely |
| `shared` | Network, Postgres, registry, logs, Container Apps environment | Pipeline |
| `app` | One environment's app, jobs and Key Vault | Pipeline, once per environment |

## Bootstrap

The pipeline can't create the identities it signs in with, so this stack is applied by hand. It also switches on the Azure services the project uses (`resource_providers_to_register` in `providers.tf`) and gives me Key Vault Secrets Officer on dev and prod, so I can set the hand-managed secrets.

Runs against the subscription the `az` CLI points at:

```bash
az account set --subscription "Azure for Students"
export ARM_SUBSCRIPTION_ID=$(az account show --query id -o tsv)
export TF_VAR_budget_email=<where budget alerts should go>
cd infra/bootstrap
```

### First time in a subscription

The state storage doesn't exist yet, so bootstrap starts with local state and then moves it into the storage it just created.

1. Use local state for now. `backend_override.tf` is git-ignored and replaces the `azurerm` backend:
   ```bash
   printf 'terraform {\n  backend "local" {}\n}\n' > backend_override.tf
   terraform init -reconfigure
   terraform apply
   ```
2. Put the new `state_storage_account` output into `infra/backend.hcl` and the `state_storage_account` default in `infra/app/variables.tf`.
3. Move the state into Azure and delete the local copies:
   ```bash
   rm backend_override.tf
   terraform init -migrate-state -backend-config=../backend.hcl
   rm terraform.tfstate terraform.tfstate.backup
   ```
4. Set the GitHub variables from the outputs: `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID` and `AZURE_PLAN_CLIENT_ID` on the repo, and `AZURE_CLIENT_ID` on the `dev` and `prod` environments (`deploy_client_ids`).

### Later changes

```bash
terraform init -backend-config=../backend.hcl
terraform apply
```

## How the other stacks are applied

`shared` and `app` are only applied by `.github/workflows/deploy.yml`. Every PR that touches `infra/` gets a plan posted as a comment, so changes are visible before they happen.

The first deploy creates Key Vault with placeholder values for the Telegram token, my Telegram ID, the Anthropic API key and the database admin URL. They are set by hand, so they never pass through this repo or Terraform state.

## Database

Postgres runs on [Neon](https://neon.tech)'s free tier, not in Azure: Azure refused a B1ms Flexible Server for the student subscription in both Sweden Central and France Central (no capacity). One Neon project holds the `danskhjaelp_dev` and `danskhjaelp_prod` databases.

- `database_host` in `app/variables.tf` is the project's host (not secret).
- `database-admin-url` in each environment's Key Vault is the owner's connection string for that environment's database, copied from Neon's Connect dialog. The release job uses it to create the app's own limited role and run migrations; the app itself only gets that limited role.

`infra/.trivyignore` lists the accepted security findings, each with its reason.
