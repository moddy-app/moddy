# Politique de confidentialité : ajouts proposés (2026-12-25)

Écarts entre la politique publiée (révision du 26 septembre 2026,
`docs.moddy.app/legal/privacy`) et le code. **À relire avant publication** : ce
n'est pas un avis juridique.

## 1. Historique chiffré des messages (absent)

À ajouter dans « Données collectées par la modération automatisée » ou à côté.
Remplacer 30 jours si `MESSAGE_VAULT_RETENTION_DAYS` a une autre valeur en
production, et ne pas publier si le coffre n'est pas activé.

> ### Historique des messages pour les logs de serveur
>
> Lorsqu'un serveur active les logs de messages supprimés ou modifiés, Moddy
> conserve une copie chiffrée des messages envoyés dans les salons concernés :
> texte, identifiant et nom d'utilisateur de l'auteur, salon, nom, taille et type
> des pièces jointes (jamais les fichiers), noms des stickers et versions
> modifiées.
>
> * **Pourquoi** : montrer aux modérateurs de ce serveur le contenu d'un message
>   supprimé ou modifié. Cette copie n'est lue qu'à ce moment-là, message par
>   message.
> * **Base légale** : intérêt légitime à la modération et à la sécurité des
>   serveurs (article 6.1.f du RGPD).
> * **Durée** : 30 jours, puis les clés de déchiffrement sont détruites et la
>   copie devient illisible.
> * **Où** : les messages chiffrés sont stockés sur Discord, dans un serveur privé
>   de Moddy ; les clés sont dans notre base de données.
> * **Vos choix** : vous pouvez supprimer votre historique à tout moment avec
>   `/privacy`, et vous opposer à toute conservation future en contactant le
>   support.
>
> Les messages privés ne sont jamais concernés. Un message affiché dans un salon
> de logs appartient ensuite au serveur, qui en choisit la durée de conservation.

Et dans « Durée de conservation », ajouter : *Historique chiffré des messages : 30 jours.*

## 2. Exercer ses droits (à ajouter dans « Vos droits »)

> La commande Discord `/privacy` vous permet de télécharger vos données et de les
> supprimer, en tout ou en partie, immédiatement. Après une suppression, vous
> recevez une attestation et une copie des données supprimées. Supprimer vos données
> AltGuard vous oblige à refaire la vérification sur les serveurs qui l'utilisent.
> Pour toute autre demande, contactez le support.

## 3. Phrases à corriger ou à compléter

- « Moddy lui-même ne collecte jamais votre adresse e-mail » : la session du
  dashboard et la table `users` en contiennent une.
- « Le contenu de vos messages privés » non collecté : les MP **envoyés par Moddy**
  sont enregistrés (`notifications`).
- Absents : niveaux et économie, transcriptions de tickets, conversations avec
  Brocoli, Lineup, rôles liés, sauvegardes de serveur.
- « Conservées indéfiniment » : le RGPD demande une durée ou un critère (articles
  5.1.e et 13.2.a). À fixer au moins pour les sanctions et les données techniques.
- « Responsable du traitement : Moddy » : l'article 13.1.a demande l'identité d'une
  personne ou d'une société, avec ses coordonnées. La même mention figure dans
  l'attestation (`privacy.certificate.text`).
