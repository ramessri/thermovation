# Oracle VM — Redis + Flower

Runs the Celery broker (Redis, password-protected, port 6380) and the Flower dashboard
(basic-auth protected, port 5555) on the free-tier Oracle VM. Both stay inside the VM's
existing spare compute/disk — no new billable resources.

## First-time setup on the VM

```
ssh delphi
# Install Docker Engine 
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER
# log out/in (or `newgrp docker`) for the group change to take effect
```

Copy this directory to the VM (from your dev machine):

```
scp -r deploy/oracle-vm delphi:~/oracle-vm
```

`deploy/oracle-vm/.env` is gitignored and holds the real passwords — it's copied as part of
the `scp` above, not regenerated on the VM.

Start the services:

```
ssh delphi
cd ~/oracle-vm
docker compose up -d
docker compose ps   # confirm both redis and flower are Up
```

Open the ports in the VM's own firewall:

```
sudo ufw allow 6380/tcp
sudo ufw allow 5555/tcp
```

## Verify

From the dev PC:

```
redis-cli -h 130.61.105.41 -p 6380 -a <REDIS_PASSWORD from .env> PING   # expect PONG
```

`http://130.61.105.41:5555` should prompt for basic auth, then show the Flower dashboard.
