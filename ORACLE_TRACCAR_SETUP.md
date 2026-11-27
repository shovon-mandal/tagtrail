# Oracle Cloud Free Tier - নিজের Traccar + Provider একসাথে

> Card নেই? VPS ছাড়া board-এই proxy চালানো যায়: `TEE_ON_BOARD_SETUP.md` দেখুন।

## কী হবে?
```
EC33 tracker → Oracle VPS :5023 (gt06-tee) ─┬→ Traccar :5024  (ACK tracker-এ ফেরত যায়)
                                            └→ Provider 43.155.30.101:8305 (শুধু copy)

TagTrail (Tinkerboard) → http://<VPS_IP>:8082  (Traccar API)
Provider app           → Provider server (আগের মতোই)
```

**কেন proxy লাগবে:** GT06 firmware একটাই server রাখে। `SERVER,0` = IP দিয়ে,
`SERVER,1` = domain দিয়ে - দুইটা একই slot, শেষ command-টাই থাকে। তাই tracker নিজে
দুই জায়গায় পাঠাতে পারে না; VPS-এর `gt06-tee` প্রতিটা packet দুই জায়গায় copy করে।

**Limitation:** tracker শুধু Traccar-এর reply পায়। Provider app থেকে পাঠানো command
tracker-এ পৌঁছাবে না - command TagTrail থেকে পাঠান। Provider app-এ location দেখা যাবে।

---

## আগে যা লাগবে
- Oracle account (card verify লাগে, Free Tier-এ charge হয় না)
- Tracker-এর IMEI (`STATUS#` / `PARAM#` reply-তে বা device-এর label-এ)
- PC-তে এই repo-র latest copy (`git pull`)

---

## Step 1: Account + VM
1. https://cloud.oracle.com/free → Start for Free
2. **Home Region: Singapore** (`ap-singapore-1`) - পরে বদলানো যায় না
3. Compute → Instances → **Create Instance**
   - Image: **Canonical Ubuntu 24.04** (aarch64)
   - Shape: **VM.Standard.A1.Flex**, 1 OCPU, 6 GB RAM
   - SSH keys: **Generate a key pair** → private key (`.key`) download করে রাখুন
   - "Out of capacity" এলে কয়েক ঘণ্টা পর আবার চেষ্টা করুন, অথবা
     `VM.Standard.E2.1.Micro` (AMD, 1 GB) নিন - script নিজেই ঠিক file নামাবে
4. Instance চালু হলে **Public IP** লিখে রাখুন

## Step 2: Oracle Security List খুলুন
Instance page → Subnet → **Security List** → **Add Ingress Rules**:

| Source CIDR | Protocol | Dest Port | কী জন্য |
|-------------|----------|-----------|---------|
| 0.0.0.0/0   | TCP      | 5023      | tracker (gt06-tee) |
| 0.0.0.0/0   | TCP      | 8082      | Traccar web + API |

5024 খুলবেন না - ওটা শুধু VPS-এর ভেতরে।

## Step 3: Script VPS-এ পাঠান ও চালান
PC-তে repo folder থেকে (Windows PowerShell-এও চলে):
```bash
scp -i path/to/ssh.key deploy/vps-setup.sh deploy/gt06-tee.py ubuntu@<VPS_IP>:~
ssh -i path/to/ssh.key ubuntu@<VPS_IP>
bash vps-setup.sh
```
Script যা করে: firewall (VM-এর ভেতরে), Traccar install (GT06 → port 5024),
`gt06-tee` service (5023 → Traccar + provider)। আবার চালালেও সমস্যা নেই।

শেষে দেখা উচিত: `5023` (python3), `5024` আর `8082` (java)।

## Step 4: Traccar-এ device যোগ করুন
1. Browser: `http://<VPS_IP>:8082` → admin account (strong password - port public)
2. **+ Device** → Name: `TrackerKing EC33`, Identifier: **IMEI**

## Step 5: Tracker-কে VPS-এ পাঠান
প্রথমে TagTrail Settings-এ Traccar URL `http://<VPS_IP>:8082` দিন, তারপর
SMS catalogue-এর **"Send to my server (<VPS_IP>)"** - অথবা হাতে:
```
SERVER,0,<VPS_IP>,5023,0#
```
`SERVER_OK` আসবে। VPS-এ দেখুন:
```bash
journalctl -u gt06-tee -f
# tracker connected ...
#   mirror ok ('43.155.30.101', 8305)   ← provider-ও পাচ্ছে
```

## Step 6: TagTrail update
Settings → Traccar URL `http://<VPS_IP>:8082`, নতুন user/password, Traccar port `5023`।
Tinkerboard-এ:
```bash
sudo systemctl restart tagtrail-web tagtrail-collector
```

## Test
Provider app আর TagTrail - দুইটাতেই একই position এলে কাজ শেষ।

---

## সমস্যা হলে
| লক্ষণ | দেখুন |
|------|------|
| tracker connect হয় না | Security List-এ 5023? `sudo iptables -L INPUT -n \| grep 5023` |
| `Traccar not reachable` | `sudo systemctl status traccar`, `ss -tlnp \| grep 5024` |
| `mirror failed` | provider server down/IP বদলেছে - TagTrail তবুও চলবে |
| Traccar-এ device offline | Identifier = IMEI ঠিক আছে? |
| Provider-এ ফেরত যেতে চাই | SMS catalogue → "Send to TrackerKing only" |

Provider address বদলালে: `/etc/systemd/system/gt06-tee.service`-এ `GT06_PROVIDER=` বদলে
`sudo systemctl daemon-reload && sudo systemctl restart gt06-tee`।
