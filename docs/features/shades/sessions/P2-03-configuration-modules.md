# P2-03 — Configuration des modules par la shade

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13), et les comptes rendus de P2-01
> et P2-02.
>
> Modèle : **Sonnet** (voir [`../README.md`](../README.md) §3, « Modèle et
> sous-agents »). Suivre le **déroulé imposé** (§3 b) et lire la section
> « 10. Précisions » en fin de fichier si elle existe. En cas de blocage
> sérieux, s'arrêter et le signaler : la session sera reprise sur Opus.

## 1. Objectif

Une shade peut **lire et modifier la configuration** des modules qui ont un
schéma machine (« active les messages de bienvenue dans #accueil »), via une
action générique `<module>.configure`, avec les mêmes validations que
`/config`, un résumé clair du changement et la possibilité de l'annuler.

## 2. Prérequis

P2-02.

## 3. À lire

- **Plan** : §6.4 (dernier paragraphe : `<module>.configure`, schéma de
  config Pydantic, modules sans schéma en lecture seule), §7 (risque
  `MEDIUM` au minimum, juge selon le seuil), §7.5 (annulation : restaurer la
  config précédente), §16 phase 3 (« remplace le salon Brocoli » : à
  **évaluer**, pas à faire sans accord).
- **Guides** : `docs/guides/MODULE_SYSTEM.md`, `docs/guides/ACTIONS.md`,
  `docs/integration/AUTOMOD_CONFIG.md` (exemple de config complexe : l'automod
  reste hors périmètre ici), docs des modules visés, `docs/features/BROCOLI_CHANNEL.md`.
- **Code** : `modules/module_manager.py` (`save_module_config`,
  `validate_config`, `get_default_config`, `on_external_config_change`),
  `modules/configs/`, `cogs/brocoli_chat.py`.

## 4. Périmètre

**Inclus** : contrat « schéma de config » sur `ModuleBase` (ex.
`CONFIG_SCHEMA: type[BaseModel] | None`) ; action générique par module
(`<module>.get_config` en `READ` avec `sensitivity`, `<module>.configure` en
`MEDIUM`, `<module>.set_state`) ; schémas pour une première série de modules
simples (proposition : `welcome_channel`, `welcome_dm`, `auto_role`,
`starboard`, `adaptive_slowmode`, `music_links`, `translate_button`,
`ai_detector`) ; résumé lisible du diff ; instantané avant / après dans
`action_runs` pour l'annulation (P2-04 branchera le bouton « annuler »).

**Exclus** : automod (config sensible, sa propre session plus tard), tickets
et logs (configs riches : vague suivante), suppression du salon Brocoli.

## 5. Travail détaillé

- Le schéma Pydantic **décrit** la config existante (même JSON en base) ;
  `validate_config` du module reste l'autorité finale (le schéma ne la
  remplace pas, il s'y ajoute pour le modèle).
- `configure` reçoit un **patch partiel** ; le runner charge la config,
  applique, valide (schéma + `validate_config`), vérifie les permissions du
  bot requises par la nouvelle config (`check_bot_perms`,
  `channel_requirements` — tous les manques d'un coup), sauvegarde via
  `save_module_config`, notifie le dashboard comme `/config` le fait.
- Messages de module contenant du texte libre (bienvenue…) : le texte proposé
  par la shade passe la modération de sortie (P1-06) ; les placeholders
  restent ceux du module.
- Le diff est montré au demandeur en une phrase dans la voix de la shade, et
  détaillé dans les logs serveur (`shades.module_configured`).

## 6. Tests

Aller-retour schéma ↔ config réelle pour chaque module ciblé ; patch partiel ;
erreurs de validation renvoyées au modèle ; permissions du bot manquantes
listées en une fois ; module sans schéma → lecture seule ; instantanés
enregistrés ; mêmes résultats qu'en passant par `/config`.

## 7. Critères de « terminé »

- [ ] « Active la bienvenue dans #accueil avec ce message » configure le
      module comme `/config` l'aurait fait, avec trace et diff.
- [ ] Aucun module sans schéma n'est modifiable par une shade.
- [ ] Recommandation écrite sur le salon Brocoli (garder / remplacer), sans
      l'avoir supprimé.
- [ ] Tests verts.

## 8. Documentation

`docs/guides/MODULE_SYSTEM.md` (contrat `CONFIG_SCHEMA`) ;
`docs/guides/ACTIONS.md` ; docs des modules concernés ; `CLAUDE.md` ;
`PLAN.md` §6.4 ; compte rendu + tableau.

## 9. Passation

Liste des modules restant sans schéma ; format des instantanés pour P2-04.
