# Board-এ Proxy - Traccar + Provider একসাথে (VPS ছাড়া, card ছাড়া)

## কী হবে?
```
EC33 tracker → public TCP address (tunnel বা real IP)
             → Tinkerboard :5023 (gt06-tee)
                  ├→ Traccar (Settings-এর traccar_url, এখন demo.traccar.org:5023) - ACK ফেরত দেয়
                  └→ Provider 43.155.30.101:8305 - শুধু copy
```
**কেন:** GT06 firmware একটাই server রাখে (`SERVER,0` = IP, `SERVER,1` = domain, একই slot)।
তাই tracker নিজে দুই জায়গায় পাঠাতে পারে না - board-এর `gt06-tee` প্রতিটা packet copy করে।

**Limitation:**
- Board বা বাসার internet বন্ধ থাকলে দুই app-এই report আসবে না।
- Provider app থেকে পাঠানো command tracker-এ যাবে না - command TagTrail থেকে পাঠান।

---

## Step 1: Board-এ proxy চালু করুন
Repo auto-update হয়ে গেলে (২ মিনিট), board-এ SSH করে:
```bash
cd ~/tagtrail
bash deploy/tee-board.sh
```
Script নিজেই TagTrail Settings থেকে Traccar আর provider-এর address পড়ে নেয়।
পরীক্ষা:
```bash
python3 -c "import socket;socket.create_connection(('127.0.0.1',5023)).close();print('OPEN')"
journalctl -u gt06-tee -n 5 --no-pager   # tracker connected + mirror ok
```

## Step 2: Tracker-এর জন্য public address
বাসার internet-এ real IP নেই, তাই বাইরে থেকে board-এর 5023-এ আসার একটা পথ লাগবে।
যেকোনো **একটা** বেছে নিন:

### উপায় ক - ISP থেকে real IP (সবচেয়ে stable)
1. ISP-কে বলুন "real IP / public IP" লাগবে (সাধারণত মাসিক অল্প চার্জ, bill-এর সাথে)
2. Router-এ **Port Forwarding**: external TCP `5023` → `192.168.0.224:5023`
3. Router-এ DHCP reservation দিয়ে board-এর IP `192.168.0.224` fix রাখুন
4. Public address = `<real IP>,5023`

### উপায় খ - Portmap.io (free, card লাগে না)
Free plan-এ একটা mapping rule পাওয়া যায়, external port random হয়।
1. portmap.io-তে account খুলুন
2. **Configurations → Create**: type **OpenVPN**, protocol **TCP** → `.ovpn` file download
3. **Mapping rules → Create**: protocol **TCP**, port on your PC = **5023**
   → address দেখাবে, যেমন `shovon-12345.portmap.host:38291` - লিখে রাখুন
4. `.ovpn` file board-এ পাঠান (PC থেকে):
   ```bash
   scp shovon-12345.ovpn shovon@192.168.0.224:~
   ```
5. Board-এ:
   ```bash
   sudo apt install -y openvpn
   sudo cp ~/shovon-12345.ovpn /etc/openvpn/client/portmap.conf
   # board-এর সব internet যেন tunnel দিয়ে না যায়:
   echo 'pull-filter ignore redirect-gateway' | sudo tee -a /etc/openvpn/client/portmap.conf
   sudo systemctl enable --now openvpn-client@portmap
   sudo systemctl status openvpn-client@portmap   # "Initialization Sequence Completed"
   ```
6. PC থেকে পরীক্ষা (PowerShell):
   ```
   Test-NetConnection shovon-12345.portmap.host -Port 38291
   ```
   `TcpTestSucceeded : True` এলে পথ খোলা।

## Step 3: TagTrail Settings
Settings → **GPS trackers** → **Both-apps address (proxy)**: `shovon-12345.portmap.host,38291`
(বা real IP হলে `<IP>,5023`) → Save।

## Step 4: Tracker-কে proxy-তে পাঠান
Tracker panel → SMS catalogue → **"Send to both apps (proxy ...)"** → `SERVER_OK`।
Board-এ দেখুন:
```bash
journalctl -u gt06-tee -f
# tracker connected ...
#   mirror ok ('43.155.30.101', 8305)
```
Tracker panel-এ "Sending to" সবুজ হয়ে **(TagTrail proxy - both apps)** দেখাবে।
Provider app আর TagTrail - দুইটাতেই position এলে কাজ শেষ।

---

## ফেরত যাওয়া / সমস্যা
| অবস্থা | কী করবেন |
|-------|---------|
| Proxy বাদ দিয়ে সরাসরি Traccar | "Send to my server" |
| শুধু provider-এ ফেরত | "Send to TrackerKing only" |
| `Traccar not reachable` | board-এর internet / traccar_url ঠিক আছে? |
| `mirror failed` | provider server down - TagTrail তবুও চলবে |
| tracker connect হয় না | tunnel চালু? Step 2-এর পরীক্ষা আবার করুন |
| Settings-এ Traccar/provider বদলেছেন | `bash deploy/tee-board.sh` আবার চালান |
| proxy পুরো সরাতে চান | `bash deploy/tee-board.sh remove` |

**সাবধান:** tunnel বা proxy চালু হওয়ার আগে tracker-কে proxy-তে পাঠাবেন না -
তাহলে tracker কোথাও পৌঁছাবে না। তখন internet দিয়ে command যাবে না, তাই ফেরাতে phone থেকে
SMS লাগবে: `SERVER,1,demo.traccar.org,5023,0#`

পরে card পেলে cloud VPS-এ নিতে চাইলে: `ORACLE_TRACCAR_SETUP.md`।
