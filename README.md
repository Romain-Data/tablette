# Tablette — tableau de bord papier

Heure, météo et usage de l'abonnement Claude sur une vieille tablette Android
(testé pour une Samsung SM-T560, Android 4.4, 1280×800), dans un style papier
noir et blanc inspiré des liseuses e-ink.

![aperçu](apercu.png)

```
tablette/
├── server.py                 serveur Python 3, sans dépendance
├── static/index.html         la page (HTML/CSS/JS ES5, compatible vieux navigateurs)
├── config.example.json       à copier en config.json
└── deploy/
    ├── install-pi.sh         installe le service sur le Raspberry Pi
    ├── tablette.service      service systemd (modèle)
    └── macos/                démarrage automatique sur Mac (ancienne installation)
```

## Ce qui est mesuré, honnêtement

Anthropic ne publie **aucune API officielle** pour les limites d'un abonnement
Pro/Max. Le serveur essaie deux sources, dans cet ordre :

1. **Jauges de l'abonnement (recommandé).** Claude Code affiche ses
   pourcentages de limite (`/usage`) en appelant un endpoint interne,
   `api.anthropic.com/api/oauth/usage`, avec son jeton de connexion. Le serveur
   utilise le même jeton et affiche les mêmes chiffres : session de 5 h,
   semaine tous modèles, semaine Opus, avec l'heure de réinitialisation. Ces
   limites sont communes à claude.ai, aux applis et à Claude Code, donc tout
   votre usage compte, quelle que soit la machine.
   *Limites :* endpoint non documenté, il peut changer ou disparaître sans
   préavis.
2. **Journaux locaux de Claude Code (repli).** Lecture de
   `~/.claude/projects/**/*.jsonl`, comme `ccusage`. *Limites :* ne voit que
   Claude Code sur la machine du serveur, sans pourcentage. **Inutile sur le
   Pi**, où vous ne codez pas : là-bas, seule la source 1 compte.

Où est le jeton :

| Machine | Emplacement | Renouvellement |
|---|---|---|
| Mac | trousseau, « Claude Code-credentials » (lecture seule) | par Claude Code quand vous l'utilisez |
| Pi / Linux | `~/.claude/.credentials.json` | par le serveur lui-même, avant expiration |

Sur le Pi, personne n'utilise Claude Code, donc le serveur renouvelle le jeton
lui-même avec le *refresh token*, comme le ferait Claude Code, et réécrit le
fichier (droits 600). C'est aussi un mécanisme non documenté. **Le Pi doit
avoir sa propre connexion** : ne copiez pas le jeton du Mac, car chaque
renouvellement invalide l'ancien refresh token et déconnecterait l'autre
machine.

`"source_usage"` dans `config.json` force une source : `auto`, `oauth`,
`logs` ou `aucune`.

## Sécurité

**Aucun secret dans le code ni dans l'historique git.** Le dépôt ne contient
que du code et un modèle de configuration (`config.example.json`, toutes les
valeurs sensibles à `null`).

* **Jeton Claude lu à l'exécution, jamais stocké dans le dépôt.** Le serveur le
  lit au moment de chaque appel : dans le trousseau macOS (entrée « Claude
  Code-credentials ») sur le Mac, ou dans le fichier local de Claude Code
  `~/.claude/.credentials.json` sur le Pi / Linux. Ce fichier est en droits 600
  et n'est jamais copié ailleurs par le serveur. L'identifiant `oauth_client_id`
  présent dans `server.py` est l'identifiant public de Claude Code, pas un
  secret.
* **`config.json` est exclu par `.gitignore`**, tout comme les archives
  `*.zip`. C'est là que vivent vos valeurs privées : lien ICS de l'agenda, clé
  healthchecks.io, `livraison_jeton`. Ne le committez jamais, et ne le collez
  pas dans une issue.
* **Route non officielle.** Les jauges viennent de
  `api.anthropic.com/api/oauth/usage`, un endpoint interne d'Anthropic, appelé
  **avec le jeton de votre propre compte**. Il n'est ni documenté ni garanti :
  il peut changer ou disparaître sans préavis. Utilisez ce projet pour votre
  compte uniquement, en connaissance de cause.
* **Ne jamais exposer le port du tableau de bord sur Internet** (8080 par
  défaut, 8090 sur le Pi). Le serveur écoute sur toutes les interfaces, sans
  authentification ni HTTPS, et `/api/data` renvoie l'état de votre
  abonnement, votre agenda et les alertes de votre machine. Gardez-le sur le
  réseau local : pas de redirection de port sur la box, pas de tunnel public,
  et limitez l'accès au sous-réseau du LAN (voir la règle `ufw` plus bas).
  Pour y accéder de l'extérieur, passez par un VPN (WireGuard, Tailscale…).

## Agenda (facultatif)

Sous l'horloge : les événements restants d'aujourd'hui et ceux de demain, lus
dans un **flux ICS en lecture seule**. Sans lien configuré, rien ne s'affiche.

**Avec Nextcloud** (appli Agenda) : menu « … » du calendrier → *Partager* →
*Partager le lien*. Le lien affiché, `https://<nextcloud>/apps/calendar/p/<jeton>`,
est celui de la page web : pour le flux ICS, gardez le jeton et écrivez dans
`config.json` sur le serveur :

```json
"agenda_ics_url": "https://<nextcloud>/remote.php/dav/public-calendars/<jeton>?export"
```

(le « lien d'abonnement » `webcal://…?export` du même menu marche aussi), puis
`sudo systemctl restart tablette`. Vérification :
`journalctl -u tablette | grep agenda` affiche le nombre d'événements lus.

**Nextcloud sur la même machine (cas du Pi, Nextcloud AIO).** Inutile de
passer par l'adresse publique (Internet, puis Cloudflare, puis retour) : le
serveur web d'AIO écoute en local sur le port `APACHE_PORT` (11000), en http,
seulement sur `127.0.0.1`. Même jeton, même contenu, sans trafic externe, et
l'agenda reste à jour si Internet est coupé :

```json
"agenda_ics_url": "http://127.0.0.1:11000/remote.php/dav/public-calendars/<jeton>?export"
```

Si `APACHE_PORT` change dans AIO, changez ce lien aussi, sinon la tablette
affiche « Agenda indisponible ».

Configuration du Pi (depuis le 28/11/2026) : agenda « Personnel » de Nextcloud,
lu par ce lien local, avec `"agenda_cache_min": 2`. Un événement ajouté
apparaît donc sur la tablette en 3 min au plus (2 min de cache, puis 1 min de
rafraîchissement de la page). Coût mesuré d'une lecture : environ 0,2 s de CPU
pour Nextcloud, 7 ms pour l'analyse, 52 Ko. À 30 lectures par heure, cela fait
environ 0,05 % du Pi. Aucune écriture sur la carte SD : le journal n'a une
ligne que quand l'agenda change.

*Autre source* : tout lien ICS en lecture seule convient, par exemple Proton
Calendar (offre payante, sur le web : Paramètres → Calendriers → *Partager avec
n'importe qui* → *Créer un lien*, en détails complets).

* **Le lien est un secret** : quiconque l'a lit tous les événements de ce
  calendrier. Il reste dans `config.json`, jamais dans git ni dans les
  journaux. En cas de doute : supprimez le lien de partage dans Nextcloud et
  créez-en un nouveau.
* Les événements sont aussi visibles par toute personne du réseau local qui
  ouvre la page du tableau de bord.
* Flux relu toutes les 10 min par défaut (`agenda_cache_min`). Si le serveur d'agenda ne répond plus,
  la dernière version reste affichée avec « Agenda non mis à jour depuis… »
  au-delà de 2 h.
* Lecteur ICS maison, sans dépendance : récurrences courantes (quotidienne,
  hebdo, mensuelle comme « dernier vendredi », annuelle), exceptions,
  occurrences déplacées, événements annulés, fuseaux et heure d'été
  (`"fuseau"`, défaut `Europe/Paris`). Non gérés : `BYSETPOS`, `BYWEEKNO`,
  `BYYEARDAY`, `RDATE`.
* **Masquer des événements** : `"agenda_exclure": ["🎾 Débrief"]` cache tout
  événement dont le titre contient un de ces textes. Majuscules et accents
  ne comptent pas, l'emoji si. Sur le Pi, cela masque les débriefs de tennis
  (créés avec ce titre exact par le « Protocole tennis » du coffre), tandis
  que le match lui-même reste affiché.
* Avec l'agenda, l'horloge rapetisse un peu et la phrase d'explication sous
  les jauges Claude disparaît, pour que tout tienne en 1280×800.

## Installation sur le Raspberry Pi (recommandé)

Empreinte : un processus Python d'environ 25 Mo de RAM, qui dort entre deux
requêtes (une par minute depuis la tablette ; météo et usage mis en cache 15 et
3 min). Le service est plafonné à 80 Mo et 15 % d'un cœur, en priorité basse,
et ne peut écrire que dans `~/.claude`.

**1. Récupérer le code.** Le dépôt est privé : le Pi y accède par une **clé de
déploiement**, limitée à ce dépôt (pas d'accès au reste du compte GitHub).
Une seule fois, sur le Pi :

```bash
ssh-keygen -t ed25519 -f ~/.ssh/github_tablette -N "" -C "pi-tablette"
printf 'Host github.com\n  IdentityFile ~/.ssh/github_tablette\n  IdentitiesOnly yes\n' >> ~/.ssh/config
```

Puis, depuis le Mac (`--allow-write` permet aussi de pousser depuis le Pi ;
sans lui, l'accès est en lecture seule) :

```bash
ssh pi cat .ssh/github_tablette.pub | gh repo deploy-key add - --repo Romain-Data/tablette --title "Raspberry Pi" --allow-write
```

Test sur le Pi : `ssh -T git@github.com` doit répondre « Hi
Romain-Data/tablette! ». Ensuite :

```bash
git clone git@github.com:Romain-Data/tablette.git ~/tablette
cd ~/tablette
cp config.example.json config.json
sed -i 's/"port": 8080/"port": 8090/' config.json
```

Sur le Pi, le tableau de bord écoute sur le **port 8090** : le 8080 par
défaut y est déjà pris par l'interface d'admin de Nextcloud AIO. Vérifiez que
le port est libre (`ss -ltn | grep 8090`), sinon choisissez-en un autre dans
`config.json`. Si le pare-feu ufw est actif, ouvrez-le au réseau local :

```bash
sudo ufw allow from 192.168.1.0/24 to any port 8090 proto tcp comment "Tableau de bord tablette depuis le LAN"
```

**2. Connecter le Pi à votre abonnement Claude**, une seule fois. Il faut un
Raspberry Pi OS **64 bits** (`uname -m` doit afficher `aarch64`) :

```bash
curl -fsSL https://claude.ai/install.sh | bash
claude          # puis /login → « Claude account with subscription »
```

Ouvrez le lien affiché sur votre Mac, validez, recollez le code dans le
terminal du Pi, puis quittez Claude Code (`/exit`). Il ne tourne pas en
permanence : seul `~/.claude/.credentials.json` est utilisé ensuite.

*Pi en 32 bits ?* Claude Code ne s'y installe pas. Connectez-vous depuis un
conteneur Linux sur le Mac, puis copiez le fichier (ce conteneur est jetable,
la connexion n'est donc utilisée que par le Pi) :

```bash
docker run --rm -it -v "$PWD:/out" node:22 bash -c \
  'npm i -g @anthropic-ai/claude-code && claude && cp ~/.claude/.credentials.json /out/'
scp .credentials.json pi@<ip-du-pi>:~/.claude/.credentials.json
rm .credentials.json
```

**3. Installer le service** :

```bash
./deploy/install-pi.sh
```

Le script crée `/etc/systemd/system/tablette.service`, le démarre et l'active
au démarrage, puis affiche l'adresse à ouvrir. Ensuite :

```bash
journalctl -u tablette -f            # journaux
sudo systemctl restart tablette      # après un git pull ou une modif de config.json
curl -s localhost:8090/api/data | python3 -m json.tool | head   # vérification
```

**4. Arrêter l'ancienne installation sur le Mac**, si elle tournait :

```bash
launchctl unload ~/Library/LaunchAgents/fr.tablette.dashboard.plist
rm ~/Library/LaunchAgents/fr.tablette.dashboard.plist
```

**5. Changer l'adresse sur la tablette** : `http://<ip-du-pi>:8090`. Android
4.4 ne résout pas les noms en `.local` : utilisez l'adresse IP, et fixez-la
dans votre box (bail DHCP statique).

**Si la carte affiche « jeton expiré » ou une erreur 401**, la connexion du Pi
a été révoquée (déconnexion depuis claude.ai, changement de mot de passe…).
Refaites l'étape 2, puis `sudo systemctl restart tablette`.

### Mettre à jour le Pi

```bash
cd ~/tablette && git pull && sudo systemctl restart tablette
```

`config.json` n'est pas suivi par git : vos réglages (port 8090, ville)
survivent aux mises à jour. Si `deploy/tablette.service` a changé, relancez
`./deploy/install-pi.sh` au lieu du simple redémarrage.

Pour couper l'accès GitHub du Pi : `gh repo deploy-key list --repo
Romain-Data/tablette`, puis `gh repo deploy-key delete <id> --repo
Romain-Data/tablette`.

## Installation sur le Mac (alternative)

```bash
cd tablette
cp config.example.json config.json   # ville : Toulouse par défaut
python3 server.py
```

* Au premier appel, macOS demande si Python peut lire l'élément de trousseau
  « Claude Code-credentials » : choisir **Toujours autoriser**.
* Si le pare-feu macOS demande d'accepter les connexions entrantes pour
  Python, accepter (sinon la tablette ne peut pas joindre le serveur).
* Adresse IP du Mac : `ipconfig getifaddr en0`.

Démarrage automatique : dans `deploy/macos/fr.tablette.dashboard.plist`,
remplacer les deux chemins (le premier par le résultat de `which python3`),
puis le copier dans `~/Library/LaunchAgents/` et lancer
`launchctl load ~/Library/LaunchAgents/fr.tablette.dashboard.plist`. Le Mac
doit rester allumé et hors veille pour que la tablette se mette à jour.

## Mode nuit

De 21 h à 9 h (`"nuit_debut"`, `"nuit_fin"` dans `config.json` ; `null` pour
désactiver), la page devient noire avec l'heure seule, en gris sombre.
**Toucher l'écran** affiche le tableau de bord complet pendant 1 minute.

**Bouton jour / nuit** (en haut à droite, aussi sur l'écran noir) : il force
l'autre mode, en priorité sur la plage horaire, **jusqu'à la prochaine bascule
automatique** (21 h ou 9 h), puis la règle horaire reprend. Exemples : nuit
forcée à 15 h → noir jusqu'à 21 h, puis nuit normale ; jour forcé à 22 h →
tableau affiché toute la nuit, jusqu'à 9 h. La mention « manuel » sur le bouton
signale le forçage ; un nouveau toucher revient à l'horaire. Le choix est
mémorisé sur la tablette (il survit à un rechargement de la page).

Une page web ne peut pas baisser le **rétroéclairage** : un écran LCD qui
affiche du noir éclaire encore un peu. Pour vraiment assombrir, la page
utilise l'interface JavaScript de **Fully Kiosk** quand elle est disponible :

* Fully → Réglages → *Advanced Web Settings* → **Enable JavaScript Interface**
  (fonction de la version Plus de Fully, selon les versions).
* La nuit, la luminosité passe à `"nuit_luminosite"` (0-255, défaut 5). Celle
  d'avant est mémorisée et rétablie le matin, même si la page a été rechargée
  entre-temps. Pour imposer une valeur de jour fixe : `"jour_luminosite"`.
* Sans cette option (ou dans un navigateur ordinaire), seul l'affichage
  change ; tout le reste fonctionne.

Les heures suivent l'horloge du serveur. Après une modification de
`config.json` : `sudo systemctl restart tablette` (la tablette se recharge
seule dans la minute).

## Alertes de la machine

En bas de l'écran, **un bandeau noir « ALERTE PI »** apparaît seulement en
cas de problème, et disparaît tout seul quand il est réglé. Sinon, le pied de
page affiche **« PI · OK »**. La nuit, une ligne discrète sous l'heure signale
les alertes. Vérification toutes les 2 min (`alertes_cache_min`).

**Vérifications locales** (sans clé ni Internet ; ignorées si la machine ne
les permet pas, sur un Mac par exemple) :

| Quoi | Alerte si | Réglage |
|---|---|---|
| Disques | plein à 90 % ou plus, absent ou non monté | `alerte_disques`, `alerte_disque_pct` |
| Température | 75 °C ou plus | `alerte_temp_c` |
| Sauvegarde | dernière exécution du service en échec, ou plus vieille que 26 h | `alerte_sauvegarde_service`, `alerte_sauvegarde_max_h` |

**healthchecks.io** (facultatif) : l'état de tous les checks du projet.

1. healthchecks.io → le projet → *Settings* → *API Access* → créer une clé
   **en lecture seule** (*read-only*). Elle ne permet ni de modifier les
   checks, ni de les pinger.
2. Sur le serveur, dans `config.json` : `"healthchecks_api_key": "…"`, puis
   `sudo systemctl restart tablette`.

Un check **en panne** (`down`) donne une alerte. Un check **en retard**
(`grace`), ou dont le nom contient un morceau de `alerte_info` (par défaut
« nouvelles images », rouge par conception jusqu'au rituel), n'apparaît que
discrètement dans le pied de page. Clé refusée ou Internet coupé : mention
« healthchecks injoignable » dans le pied de page, et une ligne dans le
journal (`journalctl -u tablette | grep alertes`).

Les noms des checks sont visibles par toute personne du réseau local qui
ouvre la page. `"alertes_actives": false` désactive tout.

## Livraison en cours (facultatif)

Aucune appli de livraison (Uber Eats, Deliveroo…) n'offre d'API client. Le
téléphone relaie donc les **notifications** de l'appli au serveur, qui en tire
l'étape et l'heure prévue. Pendant la commande, l'encadré remplace les
prévisions des 3 jours : « UBER EATS · EN ROUTE », l'heure prévue en grand
(ou la fourchette « 21:40 – 21:55 »), « dans 12 min » et l'heure de la
dernière notification reçue. La nuit, une ligne s'affiche sous l'heure.

**Entre deux notifications**, la tablette garde l'heure prévue et le compte à
rebours avance chaque minute. Elle ne sait en revanche rien de plus que la
dernière notification. Uber Eats met à jour sa notification persistante à
chaque changement d'heure prévue ou d'étape, et chaque mise à jour est relayée.

**Fin de l'encadré** : après « livrée » (affiché encore 10 min), tout de
suite après « annulée », 30 min après l'heure prévue (`livraison_marge_min`)
si la notification « livrée » s'est perdue, ou 2 h après la dernière
notification si aucune heure n'a été reconnue.

**1. Serveur** : dans `config.json`, un jeton long et aléatoire
(`python3 -c "import secrets; print(secrets.token_urlsafe(24))"`) :

```json
"livraison_jeton": "<jeton>"
```

puis `sudo systemctl restart tablette`. Sans jeton, la route n'existe pas.

**2. Téléphone Android : MacroDroid** (gratuit jusqu'à 5 macros).

* Déclencheur : *Notification* → *Notification reçue* → appli **Uber Eats**,
  texte : *tout*. Activer aussi les notifications **en cours** (persistantes)
  et leurs mises à jour, si l'option est proposée.
* Action : *Connectivité* → *Requête HTTP* → **POST** vers
  `http://<ip-du-pi>:8090/api/livraison`, en-tête `X-Jeton: <jeton>`, corps
  de type `application/json` :
  `{"titre": "…", "texte": "…"}`. Insérez le titre et le texte de la
  notification avec le bouton des *textes magiques* (les noms des variables
  dépendent de la version de MacroDroid). Si le texte contient des
  guillemets, le JSON devient invalide, mais le serveur analyse alors le corps
  brut : ça marche quand même.
* Réglages Android : donner à MacroDroid l'**accès aux notifications**, et
  le **retirer de l'optimisation de batterie** (sinon il est mis en veille).

Test depuis n'importe quelle machine du réseau local :

```bash
curl -X POST http://<ip-du-pi>:8090/api/livraison -H 'X-Jeton: <jeton>' \
  -d '{"titre": "Commande confirmée", "texte": "Arrivée prévue à 21:15"}'
```

La réponse indique ce qui a été reconnu (`"reconnu": {"etape": …, "prevue": …}`).

**3. Ajuster la reconnaissance.** Le texte exact des notifications n'est pas
documenté et peut changer. Les 30 derniers textes reçus sont gardés **en
mémoire** (jamais sur disque : ils peuvent contenir le prénom du livreur), avec
ce que le serveur y a reconnu :

```bash
curl -s localhost:8090/api/livraison -H 'X-Jeton: <jeton>' | python3 -m json.tool
```

Le journal (`journalctl -u tablette | grep livraison`) ne garde que la
longueur du texte et le résultat. Les motifs sont dans `server.py`
(`ETAPES`, `HEURE_RE`, `MINUTES_RE`). Reconnu : heures (`20:15`, `20h15`,
`8:15 PM`, fourchettes), durées (`12 min`, `12-17 min`), étapes en français et
en anglais. Une **nouvelle commande ne commence que sur une étape reconnue**
(confirmée, en préparation, en route, arrivé) : une notification publicitaire
« −30 % jusqu'à 23h » ne fait pas apparaître d'encadré.

* **Hors du Wi-Fi de la maison**, le téléphone ne joint pas le Pi : les
  notifications reçues dehors sont perdues (sans gravité, on est en général
  chez soi quand le livreur arrive).
* Tout est en mémoire : un redémarrage du service oublie la commande en cours
  jusqu'à la notification suivante.

## Bouton « Menus »

* `"menus_port"` : port de la page des menus servie par la même machine (8091 sur le Pi). Affiche le bouton
  « Menus » en haut à gauche ; vide = pas de bouton.

## Rappel mensuel

Un bandeau à contour noir en bas de l'écran rappelle une tâche du mois, par défaut le
**rituel des mises à jour du Pi**, à partir du **premier samedi du mois**.
Il reste affiché jusqu'à ce qu'on le **touche deux fois** : le premier toucher
affiche « toucher encore pour confirmer » pendant 5 s, le second le masque
jusqu'au mois suivant.

* `"rappel_texte"` : le texte ; `"rappel_jour"` : le jour de départ, au format
  des agendas (`1SA` = 1er samedi, `2MO` = 2e lundi, `-1FR` = dernier
  vendredi). L'un des deux à `null` : pas de bandeau.
* « Fait » est mémorisé **sur la tablette** (stockage du navigateur), pas sur
  le serveur. Si ce stockage est effacé, le bandeau du mois réapparaît.

## Sur la tablette

1. Ouvrir `http://<ip-du-serveur>:<port>` dans le navigateur (8090 sur le
   Pi, 8080 par défaut sur le Mac).
2. Pour un vrai mode « cadre » : **Fully Kiosk Browser** (prendre une version
   encore compatible Android 4.4 si la dernière ne s'installe pas) avec écran
   toujours allumé et page de démarrage sur l'adresse ci-dessus. Sans Fully :
   *Options développeur → Rester activé* (écran allumé en charge) et le
   navigateur en plein écran.
3. Paysage ou portrait : la mise en page s'adapte.

La météo est récupérée par le serveur (Open-Meteo, sans clé) et non par la
tablette, ce qui évite les problèmes de certificats HTTPS trop récents pour
Android 4.4. La page interroge le serveur chaque minute, et l'heure de la
tablette est recalée sur celle du serveur.
