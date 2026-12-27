#!/usr/bin/env bash
# Recette du pilote Pierre — reproductible, sur la pile locale.
#
# Déroule, contre la pile **réelle** (Caddy → FastAPI → PostgreSQL/Stalwart), les
# parcours du pilote :
#   1. Connexion Admin Pierre
#   2. Changement d'hôtel A/B (l'admin Pierre choisit l'hôtel)
#   3. Invitation puis activation d'un membre dans l'hôtel A
#   4. Accès du membre limité à sa seule boîte
#   5. Clic mesuré depuis le site de l'hôtel, visible au Dashboard
#   6. Courriel sortant puis entrant (mêmes boîtes Stalwart)
#   7. Dashboard encore consultable pendant un arrêt de Stalwart
#
# Prérequis : pile démarrée avec le build React servi par Caddy (service `web-build`)
#   docker compose -f docker-compose.yml -f docker-compose.web.yml up -d --build
#
# Usage :  ./scripts/pilot.sh
#
# Réglages (surchargables) :
#   CADDY_BASE   base HTTP servie par Caddy (défaut http://localhost:8080)
#   CADDY_HOST   hôte de l'application        (défaut app.localhost)
#   HOTEL_A_DOMAIN  domaine de l'hôtel pilote (défaut hotel-a.localhost ; en
#                   préprod, hotel-pilote.pierre-ai.fr). La clé de collecte et les
#                   adresses mail de l'hôtel en découlent.
#   SITE_KEY     clé de collecte du site (défaut : dérivée du domaine de l'hôtel)
#   ORIGIN_SITE  origine du site hôtel envoyée à la collecte
#   ORG_A / ORG_B      identifiants des deux hôtels (défaut 11 / 12)
#   MAILBOX_ID_A       boîte transmise au membre invité (défaut 25)
set -uo pipefail
cd "$(dirname "$0")/.."

BASE="${CADDY_BASE:-http://localhost:8080}"
HOST="${CADDY_HOST:-app.localhost}"
HOTEL_A_DOMAIN="${HOTEL_A_DOMAIN:-hotel-a.localhost}"
# Clé de collecte = `site-<domaine-en-slug>` (même règle que la migration 002).
DEFAULT_SITE_KEY="site-$(printf '%s' "$HOTEL_A_DOMAIN" | tr 'A-Z' 'a-z' | sed -E 's/[^a-z0-9]+/-/g')"
SITE_KEY="${SITE_KEY:-$DEFAULT_SITE_KEY}"
ORIGIN_SITE="${ORIGIN_SITE:-http://${HOTEL_A_DOMAIN}}"
ORG_A="${ORG_A:-11}"
ORG_B="${ORG_B:-12}"
MAILBOX_ID_A="${MAILBOX_ID_A:-25}"
STALWART_CONTAINER="${STALWART_CONTAINER:-hebergeur_stalwart}"
PG_CONTAINER="${PG_CONTAINER:-hebergeur_postgres}"
ADMIN_EMAIL="${ADMIN_EMAIL:-admin@pierre-ai.fr}"
ADMIN_PASSWORD="${ADMIN_PASSWORD:-admin1234}"
CLIENT_A_EMAIL="${CLIENT_A_EMAIL:-direction@${HOTEL_A_DOMAIN}}"
CLIENT_A_PASSWORD="${CLIENT_A_PASSWORD:-hotel1234}"

STAMP="$(date +%Y%m%d%H%M%S)"
MEMBER_EMAIL="pilote+${STAMP}@${HOTEL_A_DOMAIN}"
MEMBER_PASSWORD="PiloteTest123!"
PASS=0
FAIL=0

api() { # api METHOD PATH TOKEN [JSON] -> corps sur stdout, code sur stderr
  local method="$1" path="$2" token="${3:-}" body="${4:-}"
  local args=(-s -o /dev/stdout -w '\n%{http_code}' -X "$method" -H "Host: $HOST")
  [ -n "$token" ] && args+=(-H "Authorization: Bearer $token")
  [ -n "$body" ] && args+=(-H 'Content-Type: application/json' -d "$body")
  curl "${args[@]}" "${BASE}${path}"
}

check() { # check "libellé" "code attendu" "code obtenu"
  if [ "$2" = "$3" ]; then echo "  ✓ $1 ($3)"; PASS=$((PASS + 1));
  else echo "  ✗ $1 — attendu $2, obtenu $3"; FAIL=$((FAIL + 1)); fi
}

echo "Recette du pilote Pierre — $(date '+%Y-%m-%d %H:%M:%S')"
echo "Pile : $BASE (Host: $HOST), hôtels $ORG_A / $ORG_B"

# 1. Connexion Admin Pierre --------------------------------------------------
echo "1. Connexion Admin Pierre"
OUT="$(api POST /api/auth/login "" "{\"email\":\"$ADMIN_EMAIL\",\"password\":\"$ADMIN_PASSWORD\"}")"
ADMIN_TOKEN="$(printf '%s' "$OUT" | sed '$d' | python3 -c 'import sys,json;print(json.load(sys.stdin).get("access_token",""))' 2>/dev/null)"
check "Connexion admin Pierre" 200 "$(printf '%s' "$OUT" | tail -1)"

# 2. Changement d'hôtel A/B --------------------------------------------------
echo "2. Changement d'hôtel A / B"
OUT="$(api GET "/api/hotel?org_id=$ORG_A" "$ADMIN_TOKEN")"
NAME_A="$(printf '%s' "$OUT" | sed '$d' | python3 -c 'import sys,json;print(json.load(sys.stdin)["organization"]["name"])' 2>/dev/null)"
check "Hôtel A administré" 200 "$(printf '%s' "$OUT" | tail -1)"
OUT="$(api GET "/api/hotel?org_id=$ORG_B" "$ADMIN_TOKEN")"
NAME_B="$(printf '%s' "$OUT" | sed '$d' | python3 -c 'import sys,json;print(json.load(sys.stdin)["organization"]["name"])' 2>/dev/null)"
check "Hôtel B administré" 200 "$(printf '%s' "$OUT" | tail -1)"
echo "    Hôtel A = ${NAME_A:-?} · Hôtel B = ${NAME_B:-?}"

# 3. Invitation puis activation d'un membre ---------------------------------
echo "3. Invitation et activation d'un membre ($MEMBER_EMAIL)"
BODY="{\"email\":\"$MEMBER_EMAIL\",\"full_name\":\"Membre Pilote\",\"permissions\":[\"dashboard.read\",\"mail.read\",\"mail.send\"],\"mailbox_ids\":[$MAILBOX_ID_A]}"
OUT="$(api POST "/api/hotel/invitations?org_id=$ORG_A" "$ADMIN_TOKEN" "$BODY")"
check "Invitation créée" 201 "$(printf '%s' "$OUT" | tail -1)"
# Le lien ne figure plus dans la réponse (aucun secret rendu à l'opérateur) : il
# est remis au destinataire par le canal d'envoi configuré. Pile locale = mode
# `outbox` (boîte de capture) : le message est lisible dans `mail_outbox`.
INVITE_BODY="$(docker exec "$PG_CONTAINER" sh -c "psql -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -tAc \"SELECT body FROM mail_outbox WHERE to_address = '$MEMBER_EMAIL' ORDER BY id DESC LIMIT 1\"")"
TOKEN="$(printf '%s' "$INVITE_BODY" | python3 -c 'import sys,re;m=re.search(r"/invitation/(\S+)",sys.stdin.read());print(m.group(1) if m else "")')"
[ -n "$TOKEN" ] && { echo "  ✓ Lien reçu dans la boîte de capture"; PASS=$((PASS + 1)); } || { echo "  ✗ Lien absent de la boîte de capture"; FAIL=$((FAIL + 1)); }
OUT="$(api GET "/api/invitations/$TOKEN" "")"
check "Lien d'invitation ouvert (public)" 200 "$(printf '%s' "$OUT" | tail -1)"
OUT="$(api POST "/api/invitations/$TOKEN/accept" "" "{\"password\":\"$MEMBER_PASSWORD\",\"full_name\":\"Membre Pilote\"}")"
check "Invitation activée" 201 "$(printf '%s' "$OUT" | tail -1)"
MEMBER_TOKEN="$(printf '%s' "$OUT" | sed '$d' | python3 -c 'import sys,json;print(json.load(sys.stdin).get("access_token",""))' 2>/dev/null)"

# 4. Accès du membre limité à sa boîte --------------------------------------
echo "4. Accès du membre limité à sa boîte"
OUT="$(api GET /api/mail/accounts "$MEMBER_TOKEN")"
check "Comptes du membre lus" 200 "$(printf '%s' "$OUT" | tail -1)"
printf '%s' "$OUT" | sed '$d' | python3 -c "
import sys,json
rows=json.load(sys.stdin)
ids=[r['id'] for r in rows]
print('    Boîtes accessibles :', ids)
assert ids == [$MAILBOX_ID_A], f'accès non borné : {ids}'
" && { echo "  ✓ Boîte unique attendue ($MAILBOX_ID_A)"; PASS=$((PASS + 1)); } || { echo "  ✗ Le membre voit d'autres boîtes"; FAIL=$((FAIL + 1)); }

# 5. Clic mesuré depuis le site de l'hôtel ----------------------------------
echo "5. Clic mesuré depuis le site de l'hôtel A"
# Le Dashboard ne compte pas la journée en cours (fenêtre close à minuit) : on
# horodate l'événement à J-1, où il tombe dans la période « 7 derniers jours ».
OCCURRED="$(python3 -c 'from datetime import datetime,timezone,timedelta;print((datetime.now(timezone.utc)-timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"))')"
EVENTS="{\"events\":[{\"site_key\":\"$SITE_KEY\",\"session_id\":\"pilot-$STAMP\",\"event_type\":\"pageview\",\"path\":\"/\",\"occurred_at\":\"$OCCURRED\"},{\"site_key\":\"$SITE_KEY\",\"session_id\":\"pilot-$STAMP\",\"event_type\":\"action\",\"action\":\"book\",\"path\":\"/reserver\",\"occurred_at\":\"$OCCURRED\"}]}"
CODE="$(curl -s -o /tmp/pilot_collect.json -w '%{http_code}' -X POST -H "Host: $HOST" -H 'Content-Type: application/json' -H "Origin: $ORIGIN_SITE" -d "$EVENTS" "${BASE}/api/dashboard/collect")"
check "Événements collectés depuis le site" 202 "$CODE"
OUT="$(api POST /api/auth/login "" "{\"email\":\"$CLIENT_A_EMAIL\",\"password\":\"$CLIENT_A_PASSWORD\"}")"
CLIENT_TOKEN="$(printf '%s' "$OUT" | sed '$d' | python3 -c 'import sys,json;print(json.load(sys.stdin).get("access_token",""))' 2>/dev/null)"
OUT="$(api GET '/api/dashboard/summary?period=7d' "$CLIENT_TOKEN")"
check "Dashboard lu par l'hôtel A" 200 "$(printf '%s' "$OUT" | tail -1)"
printf '%s' "$OUT" | sed '$d' | python3 -c "
import sys,json
cards=json.load(sys.stdin)['cards']
visits=cards['visits'].get('sessions')
actions=cards['actions'].get('action_sessions')
print('    Visites (sessions) :', visits, '· visites avec action :', actions)
assert (visits or 0) >= 1, 'aucune visite mesurée'
assert (actions or 0) >= 1, 'aucune action mesurée'
" && { echo "  ✓ Clic mesuré visible au Dashboard"; PASS=$((PASS + 1)); } || { echo "  ✗ Clic non visible au Dashboard"; FAIL=$((FAIL + 1)); }

# 6. Courriel sortant puis entrant ------------------------------------------
echo "6. Courriel sortant (contact@) puis entrant (reservations@)"
SUBJECT="Recette pilote $STAMP"
OUT="$(api POST '/api/mail/send?mailbox_id=23' "$CLIENT_TOKEN" "{\"mailbox_id\":23,\"to\":[\"reservations@${HOTEL_A_DOMAIN}\"],\"subject\":\"$SUBJECT\",\"html_body\":\"<p>Test pilote</p>\",\"client_key\":\"pilot-$STAMP\"}")"
check "Envoi du message (sortant)" 201 "$(printf '%s' "$OUT" | tail -1)"
sleep 2
OUT="$(api GET "/api/mail/threads?mailbox_id=24&q=$(python3 -c "import urllib.parse;print(urllib.parse.quote('$SUBJECT'))")" "$CLIENT_TOKEN")"
check "Boîte destinataire lue" 200 "$(printf '%s' "$OUT" | tail -1)"
printf '%s' "$OUT" | sed '$d' | python3 -c "
import sys,json
data=json.load(sys.stdin)
print('    Fils trouvés dans reservations@ :', data.get('total'))
assert (data.get('total') or 0) >= 1, 'message entrant absent'
" && { echo "  ✓ Message entrant reçu"; PASS=$((PASS + 1)); } || { echo "  ✗ Message entrant absent"; FAIL=$((FAIL + 1)); }

# 7. Dashboard pendant un arrêt de Stalwart ---------------------------------
echo "7. Dashboard pendant un arrêt de Stalwart"
docker stop "$STALWART_CONTAINER" >/dev/null 2>&1
OUT="$(api GET '/api/dashboard/summary?period=7d' "$CLIENT_TOKEN")"
check "Dashboard consultable Stalwart arrêté" 200 "$(printf '%s' "$OUT" | tail -1)"
docker start "$STALWART_CONTAINER" >/dev/null 2>&1
for _ in $(seq 1 30); do
  [ "$(docker inspect -f '{{.State.Health.Status}}' "$STALWART_CONTAINER" 2>/dev/null)" = "healthy" ] && break
  sleep 1
done
echo "    Stalwart redémarré ($(docker inspect -f '{{.State.Health.Status}}' "$STALWART_CONTAINER" 2>/dev/null))"

echo
echo "Résultat : $PASS réussis, $FAIL échoués."
[ "$FAIL" -eq 0 ] || exit 1
