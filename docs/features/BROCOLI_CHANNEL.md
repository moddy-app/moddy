# Brocoli dans Discord : en salon et en MP

> Un salon où un administrateur configure son serveur en écrivant des phrases,
> et la même chose en MP depuis « Configurer pour moi » (§11).
> Côté bot : `cogs/brocoli_chat.py`, `services/brocoli_dm_service.py`,
> `services/brocoli_turn.py` (rendu d'un tour, commun), `services/brocoli_client.py`,
> `utils/brocoli_signature.py`, `utils/brocoli_views.py`.
> Côté backend : `website-backend`, `docs/AI_ASSISTANT.md` et
> `docs/BOT_ASSERTED_AUTH.md`.

## 1. Ce que c'est, et ce que ce n'est pas

**Brocoli** est l'assistant IA du backend. Le dashboard lui parle déjà ; ce salon
est une **deuxième interface**, pas un deuxième Brocoli.

La boucle d'agent, les outils, l'historique et **toutes les écritures** restent
dans `website-backend`. Le bot transporte des messages et affiche des
événements. Tout ce qui ressemble à une décision — quels outils existent, si une
action doit être confirmée, ce que contient un diff — appartient au backend,
volontairement : deux implémentations divergeraient, et celle de Discord serait
celle que personne n'audite.

Conséquence pratique : **il n'y a aucun prompt dans ce dépôt.** Si Brocoli
répond mal, la correction est dans `app/ai/prompts.py` ou
`app/ai/knowledge/`, pas ici.

## 2. Le flux

```
membre écrit dans #moddy-chat
        │
        ▼
cogs/brocoli_chat.on_message
        │  signe une attestation d'identité (utils/brocoli_signature)
        ▼
POST api.moddy.app/ai/conversations/{id}/messages    ← SSE
        │
        ▼
_render() : une carte éditée en place
        │
        ├─ text_delta        → texte accumulé, édité toutes les 1,5 s
        ├─ tool_call         → « Je lis la configuration actuelle… »
        ├─ permission_request→ carte de confirmation + boutons
        └─ run_end           → carte finalisée
```

### La carte de chargement

Avant **chaque** réponse — message tapé comme reprise après confirmation — le
salon reçoit d'abord une carte de chargement : un conteneur **sans couleur
d'accent** et une seule ligne, `<a:spinner:…> **Moddy** réfléchit...`.

Elle part avant même l'ouverture de la conversation, qui est déjà un aller-retour
vers le backend : la personne ne doit jamais se demander si son message a été vu.
Elle est ensuite **éditée** en réponse, pas remplacée — d'où l'absence d'accent
pendant la rédaction, pour que le passage de l'un à l'autre soit un changement de
contenu et non un saut de mise en page. La couleur n'apparaît qu'une fois la
réponse finale.

Si le tour ne produit aucun texte (il part directement sur une carte de
confirmation), la carte de chargement est **supprimée** : Discord refuse un
conteneur vide, et un « réfléchit… » resté en place ne partirait plus jamais.

### Pourquoi la carte est éditée et non renvoyée

Un message Discord ne se diffuse pas jeton par jeton. Éditer à chaque
`text_delta` viderait le bucket d'édition par salon en quelques secondes.
La carte est donc éditée sur un intervalle (`EDIT_INTERVAL`, 1,5 s) et
finalisée une fois — ce qui rend aussi l'état « réflexion » lisible au lieu de
clignotant.

## 3. Les garde-fous

### 3.1 Identité signée, portée dérivée

Le bot n'a pas de session dashboard. Il signe une **attestation d'identité** par
requête : « ce message vient du compte `X`, dans la guilde `G` ».

Il n'affirme **jamais** que `X` est administrateur. Le backend le demande à
Discord lui-même. Si l'attestation portait les droits, un secret fuité donnerait
l'administration de n'importe quel serveur.

**Ne jamais ajouter un champ `is_admin` ou `is_staff` à l'attestation**, aussi
pratique que ce soit — c'est exactement la propriété que le contrat protège.

Contrat complet (en-têtes, canonicalisation, ordre de déploiement) :
`website-backend/docs/BOT_ASSERTED_AUTH.md`.

### 3.2 Genre borné

Une conversation ouverte depuis un salon est de genre `guild_config`, et le
backend refuse tout autre genre sur ce chemin. Les outils de facturation et
d'autorité (remboursements, levée de sanction, annonces) sont **inatteignables
depuis Discord**, même si le membre appartient au staff.

### 3.3 Confirmation par carte, jamais par phrase

Une écriture passe par l'événement `permission_request`, rendu en carte avec
deux boutons. Ce n'est jamais une phrase de Brocoli du type « tu veux que je
l'applique ? ». Une action `critical` est confirmée **même en mode `auto`**, et
ce n'est pas au bot d'en décider.

Les boutons sont des `DynamicItem` persistants (`utils/brocoli_views.py`) : la
décision est scopée à une conversation **et** à une action, que ni
`interaction.guild_id` ni `interaction.user.id` ne fournissent — un `custom_id`
statique ne suffirait pas à reconstruire l'état après un redémarrage. Voir
`docs/guides/PERSISTENT_VIEWS.md`. Les deux uuid y sont écrits **sans tirets** : avec,
le `custom_id` fait 104 caractères et Discord refuse la carte (100 au plus).

La carte ne passe à « Appliqué » qu'une fois la décision acceptée par le backend.

L'expiration (`AI_ACTION_TTL`, 900 s côté backend) n'est **pas** doublée côté
bot : les boutons restent cliquables et c'est le backend qui répond « expiré ».
Refuser sur un minuteur qu'on ne possède pas dériverait de la vraie échéance.

### 3.4 Déploiement borné

La commande n'est enregistrée que sur les guildes de `BROCOLI_GUILD_IDS`.
**Liste vide = le cog ne se charge pas du tout.** Sans ce garde-fou, un
`app_commands.guilds()` sans argument enregistrerait `/brocoli` globalement, sur
tous les serveurs où Moddy est présent — l'inverse de l'intention.

`BROCOLI_GUILD_IDS` (bot) doit correspondre à `BOT_ASSERT_ALLOWED_GUILDS`
(backend). Si les deux divergent, la commande existe mais chaque message repart
en `403`.

## 4. Le salon

| | |
|---|---|
| Nom par défaut | `moddy-chat` (voisin de `moddy-updates`, créé à l'arrivée du bot) |
| Visibilité | `@everyone` : `view_channel` refusé |
| Créé par | `/brocoli`, `default_permissions(administrator=True)` |
| État | `guilds.data.brocoli` → `{channel_id, conversation_id}` |
| Salon déjà existant | `BROCOLI_CHANNEL_IDS` (voir §6) |

Le salon est réservé aux administrateurs parce que le genre `guild_config` exige
des droits d'admin côté backend : un salon ouvert à tous serait un mur de `403`.

**Une conversation par salon**, pas par membre : le salon est un fil de travail
sur un serveur, et le découper par personne ferait oublier à Brocoli ce qui vient
d'être configuré.

Une ligne commençant par `//` ou `#` est ignorée — de quoi discuter dans le salon
sans consommer un tour.

## 5. Langue

Le salon est **lu par tout le serveur** : ses cartes suivent donc la langue du
serveur (`await guild_locale(bot, guild)`), pas la langue du client de la
personne qui a cliqué. Les réponses éphémères de `/brocoli` suivent la langue de
l'utilisateur. Voir `docs/guides/SERVER_LANGUAGE.md`.

Un nom d'outil est traduit s'il figure dans `_NAMED_TOOLS`. Un outil ajouté
côté backend après ce cog retombe sur une phrase générique — i18n renvoie la clé
quand elle manque, et un `[brocoli.tools.x]` dans un salon se lit comme un bug.

## 6. Variables d'environnement

| Variable | Défaut | Effet |
|---|---|---|
| `BROCOLI_API_URL` | `https://api.moddy.app` | Base de l'API backend |
| `BOT_ASSERT_SECRET` | `""` | Secret HMAC des attestations. **Ne jamais réutiliser `TASK_STREAM_SECRET`** : celui-là protège Redis contre un attaquant qui y a déjà accès, celui-ci permet de parler au nom d'un compte |
| `BROCOLI_GUILD_IDS` | `""` | Guildes où `/brocoli` est enregistrée, séparées par des virgules. Vide = fonctionnalité désactivée |
| `BROCOLI_DM_ENABLED` | `false` | « Configurer pour moi » ouvre une conversation en MP (§11). Demande `BOT_ASSERT_ALLOWED_GUILDS=*` côté backend |
| `BROCOLI_CHANNEL_IDS` | `""` | Salons **déjà existants** à traiter comme des salons Brocoli, sans passer par `/brocoli`. Sert au serveur de test, et à reprendre la main si l'entrée en base est perdue |

`config.py` log une erreur au démarrage si `BROCOLI_GUILD_IDS` est renseignée
alors que `BOT_ASSERT_SECRET` manque ou fait moins de 32 caractères.

## 7. Erreurs affichées

`BrocoliError.code` choisit la carte (`utils/brocoli_views.notice_card`) :

| Code | HTTP | Ce que le salon dit |
|---|---|---|
| `quota` | 429 | Limite quotidienne atteinte, remise à zéro à minuit UTC |
| `unavailable` | 503 | Assistant indisponible, rien n'a été modifié |
| `busy` | 409 | Un tour est déjà en cours |
| `expired` | 409 | L'action en attente a expiré |
| `forbidden` | 401/403 | Il faut être administrateur |
| `text_only` | — | En MP, un message sans texte (image, sticker) |
| `not_configured` | — | `BOT_ASSERT_SECRET` absent |

Un code inconnu retombe sur `unavailable` avec un warning, plutôt que d'afficher
une clé i18n brute.

## 8. Tester sans toucher au bot de production

Il n'existe **aucun bot de test déployé** : les environnements de PR Railway
(`moddy-pr-*`) sont des environnements vides, sans service. Le chemin praticable
est donc un bot local.

### Ce qu'il faut

1. **Une seconde application Discord** (Developer Portal → New Application →
   Bot), invitée sur le serveur de développement avec les permissions
   `Manage Channels`, `Send Messages`, `Read Message History`. C'est ce bot de
   test qui répondra ; celui de production ne bouge pas.
2. Le salon de test doit être **visible par ce bot**.

### Option A — bot local, backend déployé (recommandé)

Le seul changement en production est le backend qui gagne un chemin
d'authentification supplémentaire, restreint à une seule guilde et inerte tant
que `BOT_ASSERT_SECRET` n'est pas posé. Le bot de production, lui, n'est pas
redéployé du tout.

```bash
# Sur le service Backend (Railway) :
#   BOT_ASSERT_SECRET=<le secret>
#   BOT_ASSERT_ALLOWED_GUILDS=<id de la guilde de dev>

# En local, dans le dépôt du bot :
export DISCORD_TOKEN=<token du BOT DE TEST>
export ENV_MODE=development
export DEV_ALLOWED_IDS=<ton id Discord>
export DATABASE_URL=<...>            # ou rien : le cache mémoire prend le relais
export BOT_ASSERT_SECRET=<le meme secret que le backend>
export BROCOLI_API_URL=https://api.moddy.app
export BROCOLI_GUILD_IDS=<id de la guilde de dev>
export BROCOLI_CHANNEL_IDS=<id du salon de test>
python main.py
```

`ENV_MODE=development` restreint le bot à `DEV_ALLOWED_IDS` : même invité
ailleurs, il ne répondra qu'à toi.

Sans `DATABASE_URL`, la conversation n'est pas persistée en base mais le cache
mémoire par salon tient le temps du processus — suffisant pour un essai.

### Option B — tout en local

Même chose, plus le backend lancé à côté
(`uvicorn app.main:app --reload --port 8080`, avec ses propres `DATABASE_URL`,
`REDIS_URL` et `OPENAI_API_KEY`), et `BROCOLI_API_URL=http://localhost:8080`.
Rien ne sort de la machine, au prix d'un Postgres et d'un Redis à fournir.

### Ce que la suite couvre déjà

`tests/test_brocoli_integration.py` fait tourner la chaîne complète contre un
**vrai serveur HTTP local** : signature, requête, flux SSE, gestion des
événements, et les messages que le salon afficherait. Le serveur de test
revérifie le HMAC avec l'algorithme du backend réécrit à la main — il refuse une
signature fausse, un rejeu et un mauvais secret, donc il prouve qu'il vérifie
au lieu de tamponner.

Ce qui n'est pas couvert et ne peut l'être hors ligne : Discord lui-même, et le
vrai backend avec un vrai modèle derrière.

## 9. Tests

`tests/test_brocoli.py` (20 cas) : la signature rejouée contre l'algorithme du
backend écrit à la main (un test qui vérifie l'implémentation avec
l'implémentation passerait même si les deux dérivaient ensemble), l'ordre
canonique des clés, la sérialisation des snowflakes en chaînes, la couverture de
chaque champ signé, l'unicité du `request_id`, le refus de signer sans secret
fort, et le parseur SSE (événements nommés, événement final sans ligne vide,
keep-alives, payload illisible, correspondance des statuts HTTP).

`tests/test_brocoli_integration.py` (6 cas) : la chaîne complète contre un vrai
serveur HTTP local (voir §8).

`tests/test_persistent_views.py` couvre `BrocoliDecisionPersistence`.

## 10. Limites connues

- **Pas de reprise de flux.** Si le bot redémarre pendant un tour, la carte reste
  en l'état ; le tour se termine côté backend mais personne ne l'affiche. Les
  boutons de confirmation, eux, survivent.
- **Un seul mode.** Le salon utilise le mode `ask` du backend. `read_only` et
  `auto` sont supportés par l'API mais ne sont pas exposés dans le salon.
- **Les questions arrivent en texte, pas en carte.** Quand Brocoli a besoin
  d'une précision, il la demande dans sa réponse : le backend n'émet que sept
  événements et aucun n'est une question. Une version antérieure suspendait le
  tour sur un outil `ask_user` ; la PR #73 du backend l'a remplacée par du texte.
  Le journal de session de la PR #72 décrit encore l'ancienne mécanique — ne pas
  s'y fier, le code fait foi.

## 11. En MP : « Configurer pour moi »

Le message envoyé à la personne qui ajoute Moddy (`utils/install_welcome.py`, et celui
du transfert depuis Manage) porte le bouton **Configurer pour moi**. Avec
`BROCOLI_DM_ENABLED`, il ouvre une conversation avec Brocoli dans ce MP
(`bot.brocoli_dm`) : la personne écrit, Brocoli répond et propose des changements à
confirmer, comme en salon.

**Quand le formulaire de l'équipe reste affiché.** Fonction éteinte, bouton cliqué hors
MP ou sans serveur connu, Moddy parti du serveur, ou personne qui n'est pas
administrateur : le backend l'exige, elle serait refusée au premier message. La raison
est dans les logs (`left to the team`). Si Discord ne dit pas en une seconde qui est
administrateur, Brocoli s'ouvre quand même et le backend tranche.

**Une demande envoyée par ce formulaire** reçoit aussi une réponse de Brocoli en MP
(`answer_request`), et la fiche de l'équipe porte le fil. Pas quand la personne a déjà
parlé avec lui de ce serveur (elle demande alors quelqu'un), a un modmail ouvert ou
n'est pas administrateur.
Le message d'ouverture porte **Parler à l'équipe** (ce même formulaire) et **Terminer** ;
une panne, un quota atteint ou un refus repropose **Parler à l'équipe**.

**Des messages simples, comme le modmail.** Ni cadre, ni titre, ni bouton sous les
réponses : Moddy « est en train d'écrire », puis envoie du texte ordinaire
(`write_turn`). Un problème tient en une ligne (`problem()`). Seule une confirmation est
une carte.

**Quel serveur.** Celui du `custom_id` du bouton, jamais un nom lu dans un message.
L'état est dans `users.data.brocoli_dm` : `{guild_id, conversation_id, locale, last_at}`,
relu à chaque message, sans copie en mémoire. Un seul serveur à la fois : le bouton d'un
autre serveur ouvre une autre conversation, et une confirmation de l'ancienne répond
« expirée ».

**Partage du MP avec le modmail.** `cogs/modmail.py` est le seul à distribuer : Brocoli
d'abord, le modmail sinon.

| Situation | Destinataire |
|---|---|
| Conversation ouverte | Brocoli |
| Réponse Discord à un message relayé d'une équipe | cette équipe |
| Ticket ouvert ou choisi en MP | l'équipe, et la conversation avec Brocoli se termine |
| **Terminer**, ou 24 h sans message (`IDLE_SECONDS`) | modmail |

**Notifications.** Les réponses de Brocoli sont une conversation, comme celles du
modmail : elles ne passent pas par `bot.notifications`. Le backend garde l'historique.

**Le fil de l'équipe** (`services/brocoli_threads.py`). Chaque conversation a un fil dans
le salon `MODDY_CONFIG_HELP_CHANNEL_ID`, un par personne et par serveur : sous la fiche de
sa dernière demande s'il y en a une, sinon sous une ligne postée pour lui. Il marche comme
un modmail, dont il utilise le relais : la personne y apparaît avec son nom et son avatar,
fichiers, réponses, modifications et suppressions suivent, `//` commence une note interne.

| Dans le fil | Effet |
|---|---|
| Écrire | Le message arrive en MP, signé. Brocoli continue de répondre |
| **Prendre la main** | Brocoli se tait, ce qu'il était en train d'écrire est abandonné, les messages de la personne vont à l'équipe (7 jours sans message au plus) |
| **Rendre à Brocoli** | Il répond à nouveau |
| Écrire quand Brocoli n'écoute plus (Terminer, 24 h) | Prend la main |

Il faut le droit `support_request`. Brocoli reçoit au tour suivant ce que l'équipe et la
personne se sont dit sans lui (`aside`, 10 lignes). Si la personne a un modmail ouvert avec
un serveur, seules ses réponses directes viennent dans le fil. La personne est prévenue que
l'équipe peut lire et répondre, et de chaque changement de main. Table `brocoli_threads`,
messages liés dans `modmail_messages.thread_id` ; `/privacy` (catégorie Brocoli) supprime
le fil. Une panne du fil ne coûte jamais sa réponse à la personne. Moddy a besoin dans ce
salon de « Créer des fils publics », « Envoyer des messages dans les fils » et « Gérer les
webhooks » (sans ce dernier, les messages sont signés au lieu de porter l'avatar).

**Mise en service**, dans cet ordre : backend déployé avec
`BOT_ASSERT_ALLOWED_GUILDS=*`, le même `BOT_ASSERT_SECRET` des deux côtés, puis
`BROCOLI_DM_ENABLED=true` sur le bot. Sans `*`, chaque message reçoit un `403`.

**Limite.** Brocoli est réservé aux administrateurs et au propriétaire. Discord laisse
« Gérer le serveur » ajouter un bot : cette personne garde le formulaire.

Moddy supprime du salon de l'équipe les messages « a commencé un fil » de ses propres
fils (`hide_notice`).

Tests : `tests/test_brocoli_dm.py`.
