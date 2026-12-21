# Host Volrix Trade on a VPS

For a small workspace in India, start with **AWS Lightsail in Mumbai**, Ubuntu 24.04 LTS
(x86-64), 8 GB RAM and a static IPv4 address. It has a predictable monthly price. Launch
[Lightsail, Linode or DigitalOcean directly](#deploy-from-the-provider-console) for a private workspace
or a hostname you own. [Azure](#deploy-on-azure) includes a DNS name for HTTPS.

## Size and monthly cost

| Starting workload | CPU and RAM | Lightsail Mumbai, Linux with IPv4 | Azure Central India, Linux |
| --- | --- | --- | --- |
| Paper trading or a few strategies with a limited feed | 2 vCPU, 8 GB | $44 with 160 GB SSD | About $50 with 128 GiB SSD, B2as v2 |
| More strategies, wider subscriptions or frequent backfills | 4 vCPU, 16 GB | $84 with 320 GB SSD | About $86 with 128 GiB SSD, B4as v2 |

These are starting estimates. Memory usage varies with
the number of instruments, active Python processes, retained ticks and historical downloads.
Watch memory, disk space and CPU during a full market session on Paper. Monitor CPU credits
on burstable instances and switch to sustained CPU capacity if they run low.

Prices in USD, checked 17 December 2026. [Lightsail pricing](https://aws.amazon.com/lightsail/pricing/)
lists half the advertised transfer allowance in Mumbai. The Azure estimates use 730 hours
at $0.0492 or $0.0984 per hour for a [Basv2 VM](https://learn.microsoft.com/en-us/azure/virtual-machines/sizes/general-purpose/basv2-series),
$10.56 for an E10 Standard SSD and $0.005 per hour for a static Standard IPv4 address.
See the [Azure retail price API](https://learn.microsoft.com/en-us/rest/api/cost-management/retail-prices/azure-retail-prices)
and check the [pricing calculator](https://azure.microsoft.com/en-us/pricing/calculator/)
before deploying. Taxes, backups, disk operations and additional network traffic can cost extra.

## Deploy from the provider console

The [first-boot script](../deploy/cloud-init.sh) installs Docker and Volrix on a **new Ubuntu
24.04 LTS x86-64 server**. It downloads the public `v0.1.0` tag from `volrixqt/volrix-trade`.
Until that release is public, use [manual setup](#manual-setup).

1. Open the script on GitHub and choose **Copy raw file**. Include the first line, `#!/bin/bash`.
   Do not paste credentials, private SSH keys or broker details into startup scripts.
2. Open the provider console below. Choose a region, Ubuntu 24.04, an 8 GB plan with a
   public IPv4 address and an SSH key you control. Paste the script in the indicated field.
3. Leave the script unchanged for **private access**. For **HTTPS**, add a line such as
   `VOLRIXDOMAIN=trade.example.com` immediately below `set -euo pipefail` in the pasted copy.
   Use a hostname you own without a protocol or path.
4. Configure the provider firewall. Allow SSH (TCP 22) only from your public IPv4 address
   with `/32`. For HTTPS also allow TCP 443 from the internet. Remove any default public
   HTTP rules. Keep TCP 80 and 8080 closed on both IPv4 and IPv6. Review costs before
   creating the server. Apply these rules immediately after creation if the provider
   only offers firewall settings then.

| Provider | Suggested location | Startup field | SSH user |
| --- | --- | --- | --- |
| [AWS Lightsail](https://lightsail.aws.amazon.com/ls/webapp/create/instance) | Mumbai | OS Only → Ubuntu → [Add launch script](https://docs.aws.amazon.com/lightsail/latest/userguide/lightsail-how-to-configure-server-additional-data-shell-script.html) | `ubuntu` |
| [Akamai Linode](https://cloud.linode.com/linodes/create) | Mumbai 2 | [Add User Data](https://techdocs.akamai.com/cloud-computing/docs/add-user-data-when-deploying-a-compute-instance) | `root` |
| [DigitalOcean Droplet](https://cloud.digitalocean.com/droplets/new) | Bengaluru | Additional Options → [Startup scripts](https://docs.digitalocean.com/products/droplets/how-to/provide-user-data/) | `root` |

On Lightsail, [attach a static IP](https://docs.aws.amazon.com/lightsail/latest/userguide/lightsail-create-static-ip.html)
before configuring DNS or registering the outbound IP with a broker. On Linode and DigitalOcean
the instance's own public address can change on replacement. For HTTPS, point the hostname's
DNS A record to the server's public IPv4 address.

### First sign-in

Run the following on your computer. Replace `SERVER_IP` with the public IPv4 address and
use `ubuntu` instead of `root` on Lightsail. Add `-i path/to/private_key` after `ssh` if needed.

```sh
ssh -L 8080:127.0.0.1:8080 root@SERVER_IP
```

In that SSH session, wait for the build and check the API. The VM can be running while the
first build is still in progress.

```sh
sudo cloud-init status --wait
curl -fsS http://127.0.0.1:8080/api/health
```

When the API returns `{"status":"ok"}`, create your owner account.

- **Private** — keep SSH open and visit [localhost:8080](http://localhost:8080) on your computer.
- **HTTPS** — visit your domain and enter the one-time code printed by
  `sudo grep 'setup code:' /root/volrix-install.log`. Caddy requests a certificate on first use.
  Keep the log private and remove it after signing in.

Enable two-factor authentication and [start on Paper](../README.md#your-first-paper-run).
If the health check fails, see [troubleshooting](#if-setup-stalls).

### AWS CloudFormation

The [Lightsail template](../deploy/lightsail.yaml) creates the 8 GB Ubuntu instance, attaches
a static IPv4 address and configures the firewall in one stack. Use it **instead of** creating
a server manually. It retrieves the tagged startup script and checks its SHA-256 digest.

1. Download `lightsail.yaml` using **Download raw file**. In [CloudFormation in Mumbai](https://ap-south-1.console.aws.amazon.com/cloudformation/home?region=ap-south-1#/stacks/create),
   select **Upload a template file** and choose the downloaded YAML.
2. Choose a new stack name. Enter your computer's public IPv4 in **AdminIPv4** without `/32`.
   Enter an existing regional Lightsail **KeyPairName** or leave it blank for the regional
   default. Make sure you have the matching private key.
3. Leave **Domain** as `private` or enter a lowercase hostname for HTTPS. Review the costs and
   create the stack. When it finishes, find **PublicIPv4**, **SshCommand** and **WorkspaceUrl**
   in **Outputs**. For HTTPS, set the DNS A record to **PublicIPv4**. Run **SshCommand** on
   your computer and follow [first sign-in](#first-sign-in).

### Reuse the installer on Linode

To avoid pasting the script for each new instance, save [cloud-init.sh](../deploy/cloud-init.sh)
as an [account StackScript](https://techdocs.akamai.com/cloud-computing/docs/getting-started-with-stackscripts)
with Ubuntu 24.04 LTS as the compatible image. Choose **Deploy New Linode** on the StackScript.
The optional hostname field defaults to `private`. Follow the firewall and sign-in steps above.
The StackScript runs the installer directly, so use the API health check to confirm completion.

### Create from a provider CLI

These optional commands create **billable resources** with your authenticated provider CLI.
Run just one from the repository root. All three examples use private access. Replace the
placeholder values with your own. For Linode and DigitalOcean, create an SSH-only firewall
first, as described above.

For **AWS Lightsail**, supply your public IPv4 address without a prefix and the name of a
Lightsail SSH key pair in Mumbai. The [CloudFormation stack](#aws-cloudformation) sets up the
firewall and static IP. Use its **Outputs** to connect after creation completes.

```sh
aws cloudformation create-stack --region ap-south-1 --stack-name volrix \
  --template-body file://deploy/lightsail.yaml \
  --parameters ParameterKey=AdminIPv4,ParameterValue=YOUR_PUBLIC_IP \
               ParameterKey=KeyPairName,ParameterValue=YOUR_LIGHTSAIL_KEY_NAME
```

For [DigitalOcean](https://docs.digitalocean.com/reference/doctl/reference/compute/droplet/create/),
create a firewall targeting the `volrix` tag and use a registered SSH key ID.

```sh
doctl compute droplet create volrix --region blr1 --size s-4vcpu-8gb \
  --image ubuntu-24-04-x64 --ssh-keys SSH_KEY_ID --tag-names volrix \
  --user-data-file deploy/cloud-init.sh --wait
```

For [Linode](https://techdocs.akamai.com/cloud-computing/docs/add-user-data-when-deploying-a-compute-instance),
use the ID of your Cloud Firewall and the path to your SSH public key.

```sh
linode-cli linodes create --label volrix --region in-bom-2 --type g6-standard-4 \
  --image linode/ubuntu24.04 --authorized_keys "$(cat ~/.ssh/id_ed25519.pub)" \
  --firewall_id FIREWALL_ID --metadata.user_data "$(openssl base64 -A -in deploy/cloud-init.sh)"
```

## Deploy on Azure

The [Deploy to Azure button](../README.md#deploy-to-the-cloud) opens a
[deployment form](https://learn.microsoft.com/en-us/azure/azure-resource-manager/templates/deploy-to-azure-button).
It requires a public `volrixqt/volrix-trade` repository with the `v0.1.0` tag. Until publication,
use the [manual setup](#manual-setup) with a checkout you can access.

1. Sign in to Azure, select a subscription and create a **new, empty resource group** for the
   workspace. Leave the location at `centralindia` and size at `Standard_B2as_v2` to start.
2. Enter your computer's current public IPv4 address in **Admin IPv4**, without `/32`.
   Paste only your **SSH public key**, such as the contents of `~/.ssh/id_rsa.pub`. Keep the
   private key on your computer. The default Linux username is `volrix`.
3. Review the resources and charges, then confirm deployment. On the deployment's **Outputs**
   page, copy `sshCommand`, `workspaceUrl` and `staticIPv4`. Run the SSH command on your
   computer. If you use a non-default key, add `-i path/to/private_key` after `ssh`.
4. Wait for the installation to finish inside the VM. Azure can report success while Docker
   is still building the images. Run the following in the SSH session.

   ```sh
   sudo cloud-init status --wait
   sudo grep 'setup code:' /root/volrix-install.log
   ```

5. When cloud-init reports `done`, open **workspaceUrl** over HTTPS. Caddy requests a
   certificate on first use. Enter the one-time code to create the owner account, enable
   two-factor authentication and follow the [paper setup](../README.md#your-first-paper-run).
   Keep the install log private. Once you have signed in, remove it with
   `sudo rm /root/volrix-install.log`.

The VM has a static public IP and an Azure DNS name. You do not need to buy a domain.
The network security group allows public TCP 443 and restricts TCP 22 to your supplied IPv4
address. If your address changes, update the SSH rule in Azure. TCP 80 and 8080 stay closed
to the internet. Caddy can use the [TLS-ALPN challenge](https://caddyserver.com/docs/automatic-https#tls-alpn-challenge)
on port 443. To use your own name later, point its A record at `staticIPv4`, link it in
**Settings → Domain** and update broker redirect URLs.

## If setup stalls

Over SSH, inspect the private log with `sudo tail -n 80 /root/volrix-install.log`. If the log
is missing, check `sudo cloud-init status --long` and `sudo tail -n 80 /var/log/cloud-init-output.log`.
For a CloudFormation download failure, verify the tag and script checksum. Once the checkout exists, use
`sudo -i` and `cd /opt/volrix-trade`, then run `docker compose ps -a` and
`curl -fsS http://127.0.0.1:8080/api/health`. If local health succeeds, check DNS and TCP
443 before retrying HTTPS. Never ignore a certificate warning to enter your credentials.

If installation failed after cloning, fix the reported error and run
`VOLRIX_DOMAIN=your-hostname ./scripts/install.sh` from that directory as root.
Use your hostname without `https://`. For a private installation, run
`VOLRIX_ACCESS=local ./scripts/install.sh` instead. Until the owner account exists,
each public reinstall generates a new setup code and invalidates the previous one.

## Manual setup

1. On Lightsail, select Mumbai, Ubuntu 24.04 LTS and a Linux plan with IPv4. [Attach a static
   IPv4 address](https://docs.aws.amazon.com/lightsail/latest/userguide/lightsail-create-static-ip.html)
   before configuring DNS or registering an outbound address with a broker.
2. Restrict SSH to your own IP. For private access, remove public HTTP and HTTPS rules from
   both IPv4 and IPv6 firewalls. For public access, allow TCP 443 and use a domain.
3. Connect over SSH. Install Git, OpenSSL and [Docker Engine with the Compose plugin](https://docs.docker.com/engine/install/ubuntu/).
   Run `sudo -i` if Docker requires root, then follow the [quick start](../README.md#quick-start)
   in that shell. Choose **2** for an SSH tunnel or **1** with a domain for HTTPS.
4. On an 8 GB server, start with `STRATEGY_MEMORY_LIMIT=4g` in the generated `.env` and run
   `docker compose up -d` before starting strategies. The Azure template sets this limit
   automatically to 4 GiB or 8 GiB according to VM size. This caps the strategy container.
   Other services also need memory.

## Backups, updates and costs

Back up the [data volumes and keys](../README.md#updates-and-backups) off the VM and rehearse
a restore. Use the existing checkout for updates. The installer runs once at first boot.
Changing the template does not upgrade an existing installation.

For a disposable CloudFormation deployment, deleting the stack deletes the server, data and
static IP. For console and CLI installations, remove the instance and release any unused
static IPs in the provider console after saving the data you need.

A stopped VM can still incur disk and IP charges. To remove a disposable Azure installation,
verify the resource group contains only that installation, save any data you need and delete
the group. This permanently removes the workspace and its IP.
