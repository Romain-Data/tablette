# Tablette — tableau de bord papier

Heure, météo et usage de l'abonnement Claude sur une vieille tablette Android
(testé pour une Samsung SM-T560, Android 4.4, 1280×800), dans un style papier
noir et blanc inspiré des liseuses e-ink.

![aperçu](apercu.png)

```
tablette-dashboard/
├── server.py            serveur Python 3, sans dépendance
├── static/index.html    la page (HTML/CSS/JS ES5, compatible vieux navigateurs)
├── config.example.json  à copier en config.json
└── fr.tablette.dashboard.plist   démarrage automatique sur macOS (optionnel)
```

## Ce qui est mesuré, honnêtement

Anthropic ne publie **aucune API officielle** pour les limites d'un abonnement
Pro/Max. Le serveur essaie deux sources, dans cet ordre :

1. **Jauges de l'abonnement (recommandé).** Claude Code affiche ses
   pourcentages de limite (`/usage`) en appelant un endpoint interne,
   `api.anthropic.com/api/oauth/usage`, avec le jeton de connexion qu'il range
   dans le trousseau macOS. Le serveur lit ce jeton (sans jamais le modifier)
   et affiche les mêmes chiffres : session de 5 h, semaine tous modèles,
   semaine Opus, avec l'heure de réinitialisation. Ces limites sont communes à
   claude.ai, aux applis et à Claude Code, donc tout votre usage compte.
   *Limites :* endpoint non documenté, il peut changer ou disparaître sans
   préavis ; le jeton expire et n'est renouvelé que lorsque vous utilisez
   Claude Code (sinon, repli automatique sur la source 2).
2. **Journaux locaux de Claude Code (repli).** Lecture de
   `~/.claude/projects/**/*.jsonl`, comme `ccusage` : jetons consommés dans la
   fenêtre de 5 h en cours et sur 7 jours. *Limites :* ne voit que Claude Code
   sur cette machine (pas les conversations claude.ai) et ne donne pas de
   pourcentage, car la limite en jetons n'est pas publiée.

`"source_usage"` dans `config.json` force une source : `auto`, `oauth`,
`logs` ou `aucune`.

## Installation sur le Mac

```bash
cd tablette-dashboard
cp config.example.json config.json   # ville : Toulouse par défaut
python3 server.py
```

* Au premier appel, macOS demande si Python peut lire l'élément de trousseau
  « Claude Code-credentials » : choisir **Toujours autoriser**.
* Si le pare-feu macOS demande d'accepter les connexions entrantes pour
  Python, accepter (sinon la tablette ne peut pas joindre le serveur).
* Adresse IP du Mac : `ipconfig getifaddr en0`. Vérifier depuis le Mac :
  `http://localhost:8080`.

**Démarrage automatique** : dans `fr.tablette.dashboard.plist`, remplacer les
deux chemins (le premier par le résultat de `which python3`), puis :

```bash
cp fr.tablette.dashboard.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/fr.tablette.dashboard.plist
```

Le Mac doit être allumé et non en veille pour que la tablette se mette à jour ;
l'heure, elle, continue de tourner sur la tablette.

## Sur la tablette

1. Ouvrir `http://<ip-du-mac>:8080` dans le navigateur.
2. Pour un vrai mode « cadre » : **Fully Kiosk Browser** (prendre une version
   encore compatible Android 4.4 si la dernière ne s'installe pas) avec écran
   toujours allumé et page de démarrage sur l'adresse ci-dessus. Sans Fully :
   *Options développeur → Rester activé* (écran allumé en charge) et le
   navigateur en plein écran.
3. Paysage ou portrait : la mise en page s'adapte.

La météo est récupérée par le serveur (Open-Meteo, sans clé) et non par la
tablette, ce qui évite les problèmes de certificats HTTPS trop récents pour
Android 4.4. La page interroge le serveur chaque minute, et l'heure de la
tablette est recalée sur celle du Mac.
