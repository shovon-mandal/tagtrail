# Oracle Cloud Free Tier — Traccar Setup Guide

## কী হবে?
```
Tracker (EC33) → Oracle VPS Traccar (port 5023) → raw forward → Provider (43.155.30.101:8305)
                        ↓
              TagTrail reads via API (port 8082)
```
**ফলাফল:** Provider app ✅ + TagTrail ✅ — দুইটাই কাজ করবে!

---

## Step 1: Oracle Cloud Account তৈরি করুন

1. যান: https://cloud.oracle.com/free
2. **Start for Free** ক্লিক করুন
3. তথ্য দিন: নাম, email, country (Bangladesh)
4. Credit/debit card দিতে হবে — **কিন্তু charge হবে না**, শুধু verify করে
5. **Home Region** নির্বাচন করুন — Singapore (`ap-singapore-1`) বা Mumbai (`ap-mumbai-1`) সবচেয়ে কাছে
6. Account তৈরি হলে login করুন

---

## Step 2: ARM VM তৈরি করুন

1. Login করে **Compute → Instances → Create Instance** যান
2. সেটিংস:
   - **Name:** `traccar`
   - **Image:** Ubuntu 22.04 (or 24.04) — Canonical Ubuntu, **aarch64**
   - **Shape:** `VM.Standard.A1.Flex` — **1 OCPU, 6 GB RAM** (free tier-এ যথেষ্ট)
   - **Boot volume:** 50 GB (default)
   - **SSH key:** আপনার SSH public key আপলোড করুন (অথবা নতুন তৈরি করে private key ডাউনলোড করুন)
3. **Create** ক্লিক করুন
4. Instance চালু হলে **Public IP** নোট করুন (যেমন: `129.154.xx.xx`)

---

## Step 3: Firewall / Security List খুলুন

Oracle Cloud এ port খুলতে হবে:

1. **Networking → Virtual Cloud Networks** যান
2. আপনার VCN ক্লিক করুন → **Security Lists** → Default Security List
3. **Add Ingress Rules** — নিচের port গুলো যোগ করুন:

| Source CIDR    | Protocol | Dest Port | Description      |
|----------------|----------|-----------|------------------|
| 0.0.0.0/0      | TCP      | 5023      | GT06 tracker     |
| 0.0.0.0/0      | TCP      | 8082      | Traccar web UI   |

4. Save করুন

---

## Step 4: VM এ SSH করে Traccar Install করুন

```bash
# SSH connect
ssh ubuntu@<YOUR_PUBLIC_IP>

# Update system
sudo apt update && sudo apt upgrade -y

# Open ports in Ubuntu firewall (iptables)
sudo iptables -I INPUT -p tcp --dport 5023 -j ACCEPT
sudo iptables -I INPUT -p tcp --dport 8082 -j ACCEPT
sudo netfilter-persistent save

# Download & install Traccar (latest version)
cd /tmp
wget https://github.com/traccar/traccar/releases/download/v6.5/traccar-linux-arm64-6.5.zip
unzip traccar-linux-arm64-6.5.zip
sudo ./traccar.run

# Traccar is now installed at /opt/traccar/
```

---

## Step 5: Traccar Configuration — Forwarding সেটআপ

```bash
sudo nano /opt/traccar/conf/traccar.xml
```

নিচের মতো করুন:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE properties SYSTEM 'http://java.sun.com/dtd/properties.dtd'>
<properties>

    <entry key='database.driver'>org.h2.Driver</entry>
    <entry key='database.url'>jdbc:h2:./data/database</entry>
    <entry key='database.user'>sa</entry>
    <entry key='database.password'></entry>

    <!-- GT06 protocol port (TrackerKing EC33 uses this) -->
    <entry key='gt06.port'>5023</entry>

    <!-- RAW data forwarding to provider server -->
    <entry key='server.forward'>43.155.30.101</entry>

</properties>
```

**গুরুত্বপূর্ণ:** `server.forward` raw data forward করে — same GT06 protocol, same port। Provider server 8305 port-এ listen করে, কিন্তু `server.forward` same port ব্যবহার করে (5023)। যদি provider-এর port আলাদা হয়, তাহলে port forwarding দরকার হতে পারে।

**Update:** Provider server port 8305 হলে, `server.forward` সরাসরি কাজ নাও করতে পারে কারণ এটা same port-এ forward করে। সেক্ষেত্রে alternative: Traccar `forward.url` ব্যবহার করে processed data পাঠানো যায়, তবে provider-এর server সেটা accept নাও করতে পারে কারণ তারা raw GT06 protocol expect করে।

**Solution:** একটা ছোট TCP proxy script চালিয়ে port 5023 → 43.155.30.101:8305 forward করা যায়। নিচে Step 5b তে দেখুন।

---

## Step 5b: TCP Proxy (যদি port আলাদা হয়)

```bash
sudo apt install -y socat

# Create a systemd service for the proxy
sudo tee /etc/systemd/system/gt06-forward.service << 'EOF'
[Unit]
Description=GT06 TCP Forward to Provider
After=network.target

[Service]
Type=simple
# Listen on port 15023 locally, forward to provider 43.155.30.101:8305
ExecStart=/usr/bin/socat TCP-LISTEN:15023,fork,reuseaddr TCP:43.155.30.101:8305
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable gt06-forward
sudo systemctl start gt06-forward
```

তারপর traccar.xml এ:
```xml
<entry key='server.forward'>127.0.0.1</entry>
```

**ব্যাখ্যা:** Traccar raw data forward করবে 127.0.0.1:5023 → socat সেটা receive করে port 15023 তে... 

আসলে `server.forward` same port-এ পাঠায়, তাই socat দিয়ে আলাদাভাবে handle করতে হবে। সবচেয়ে সহজ উপায়:

**Alternative approach — Traccar port 5023 + socat mirror:**

```bash
# socat will listen on port 5023 (tracker connects here)
# and fork connections to BOTH Traccar (local 5024) AND provider (43.155.30.101:8305)

# Change Traccar to listen on port 5024 instead:
# In traccar.xml: <entry key='gt06.port'>5024</entry>

# Then use a tee-proxy script:
sudo tee /usr/local/bin/gt06-tee.py << 'PYEOF'
#!/usr/bin/env python3
"""TCP tee: accept on :5023, relay to Traccar(:5024) AND provider(:8305)."""
import socket, threading, select, sys

LISTEN_PORT = 5023
TARGETS = [("127.0.0.1", 5024), ("43.155.30.101", 8305)]

def relay(src, dsts, label):
    """Read from src, write to all dsts. When src closes, close dsts."""
    try:
        while True:
            data = src.recv(4096)
            if not data:
                break
            for d in dsts:
                try:
                    d.sendall(data)
                except Exception:
                    pass
    except Exception:
        pass
    finally:
        src.close()
        for d in dsts:
            try: d.close()
            except: pass

def reverse_relay(remote, client, label):
    """Read from one remote, write back to client."""
    try:
        while True:
            data = remote.recv(4096)
            if not data:
                break
            try:
                client.sendall(data)
            except:
                break
    except:
        pass

def handle(client, addr):
    print(f"[+] {addr} connected")
    remotes = []
    for host, port in TARGETS:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(10)
            s.connect((host, port))
            s.settimeout(None)
            remotes.append(s)
            print(f"    -> connected to {host}:{port}")
        except Exception as e:
            print(f"    !! failed {host}:{port}: {e}")
    if not remotes:
        client.close()
        return
    # client→remotes (send tracker data to both)
    t = threading.Thread(target=relay, args=(client, remotes, "c→r"), daemon=True)
    t.start()
    # first remote (Traccar) → client (send responses back to tracker)
    t2 = threading.Thread(target=reverse_relay, args=(remotes[0], client, "r→c"), daemon=True)
    t2.start()

def main():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", LISTEN_PORT))
    srv.listen(10)
    print(f"GT06 tee listening on :{LISTEN_PORT} → {TARGETS}")
    while True:
        c, a = srv.accept()
        threading.Thread(target=handle, args=(c, a), daemon=True).start()

if __name__ == "__main__":
    main()
PYEOF

sudo chmod +x /usr/local/bin/gt06-tee.py
```

Systemd service:
```bash
sudo tee /etc/systemd/system/gt06-tee.service << 'EOF'
[Unit]
Description=GT06 TCP Tee Proxy (tracker → Traccar + Provider)
After=network.target traccar.service

[Service]
Type=simple
ExecStart=/usr/bin/python3 /usr/local/bin/gt06-tee.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable gt06-tee
sudo systemctl start gt06-tee
```

---

## Step 6: Traccar চালু করুন

```bash
# Edit traccar.xml — set GT06 port to 5024 (tee proxy will use 5023)
sudo nano /opt/traccar/conf/traccar.xml
# Change: <entry key='gt06.port'>5024</entry>

# Start/restart Traccar
sudo systemctl restart traccar
sudo systemctl status traccar

# Verify ports
ss -tlnp | grep -E '5023|5024|8082'
# Should see:
#   5023 → gt06-tee.py
#   5024 → traccar (java)
#   8082 → traccar web
```

---

## Step 7: Traccar এ Device যোগ করুন

1. Browser এ যান: `http://<YOUR_PUBLIC_IP>:8082`
2. Admin account তৈরি করুন
3. Device যোগ করুন:
   - **Name:** TrackerKing EC33
   - **Identifier:** আপনার tracker-এর IMEI নম্বর

---

## Step 8: Tracker কে নতুন server-এ পাঠান

TagTrail থেকে SMS command পাঠান:

```
SERVER,0,<YOUR_ORACLE_PUBLIC_IP>,5023,0#
```

---

## Step 9: TagTrail update করুন

Tinkerboard এ TagTrail-এর database settings update করুন — Traccar URL পরিবর্তন করুন:

**Settings → Traccar URL:** `http://<YOUR_ORACLE_PUBLIC_IP>:8082`
**Traccar User/Password:** আপনার নতুন Traccar-এর credentials

---

## Summary

| Component | Address | Port |
|-----------|---------|------|
| Tracker connects to | Oracle VPS | 5023 (tee proxy) |
| Tee proxy forwards to | Traccar (local) | 5024 |
| Tee proxy forwards to | Provider (43.155.30.101) | 8305 |
| TagTrail reads from | Oracle VPS Traccar API | 8082 |
| Provider app reads from | Provider server | 8305 |

🎉 **দুইটা app-ই কাজ করবে!**
