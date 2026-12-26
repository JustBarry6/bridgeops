# BridgeOps

![CI](https://github.com/JustBarry6/bridgeops/actions/workflows/ci.yml/badge.svg)

**Des fichiers qui partent à l'heure, dans le bon ordre, et quelqu'un de prévenu quand l'un d'eux n'arrive pas.**

<p align="center">
  <a href="https://www.youtube.com/watch?v=0Z09mSxOwFk"><img src="docs/video-demo.png" width="800" alt="Voir la démonstration de BridgeOps en vidéo"></a>
</p>
<p align="center">
  <b><a href="https://www.youtube.com/watch?v=0Z09mSxOwFk">▶ Voir la démonstration en vidéo</a></b>
</p>

## Pourquoi

Pendant mon stage, j'ai travaillé sur une *gateway*, un programme qui transfère des fichiers d'un serveur à l'autre. Elle ne décidait de rien : elle exécutait ce que lui commandait Control-M, un autre logiciel, chargé du planning.

J'ai voulu voir ce que donnerait une seule application, plus légère, qui fait les deux : décider quand un fichier doit partir, l'envoyer, puis vérifier qu'il est bien arrivé.

BridgeOps est un projet personnel. Il n'a pas été utilisé dans cette entreprise et ne prétend pas remplacer Control-M.

## Ce que ça fait

Prenons une boutique. Chaque matin, les ventes de la veille doivent arriver avant le stock, et le stock avant le rapport de la direction.

- **Planifier.** Un envoi part à heure fixe, à la suite d'un autre, ou à la main.
- **Attendre.** Si le fichier n'est pas encore là, BridgeOps patiente jusqu'à l'heure limite, ou 15 minutes pour un envoi lancé à la main.
- **Vérifier.** Il relit chaque fichier à l'arrivée et le compare à l'original.
- **Bloquer.** Si les ventes n'arrivent pas, le stock et le rapport ne partent pas avec des données incomplètes.
- **Prévenir.** Un e-mail dit ce qui a échoué, pourquoi, et ce qui attend à cause de lui.
- **Reprendre.** Un clic sur « Réessayer » relance l'envoi, puis toute la suite.

![La journée dans BridgeOps : un envoi a échoué, les deux suivants l'attendent](docs/aujourdhui.png)

Les fichiers voyagent entre des « lieux », par exemple la boutique et le siège. Un lieu est un serveur SFTP ou un stockage Azure Blob Storage.

## Essayer

Il faut seulement Docker Desktop. Il n'y a rien à configurer.

```bash
docker compose up --build --wait
```

1. Ouvre `http://localhost:8000` et clique sur « Essayer sans compte ».
2. Clique sur « Voir un exemple ». Trois envois partent l'un après l'autre, et un quatrième attend une facture.
3. Clique sur « Déposer un fichier d'exemple ». BridgeOps trouve la facture et l'envoie tout seul.

Pour voir une panne :

1. Arrête le serveur de la boutique avec `docker compose stop sftp-test`.
2. Ouvre le détail de « Ventes du jour » et clique sur « Envoyer à nouveau ». Après quatre essais, en une minute environ, l'envoi échoue et les suivants sont bloqués.
3. Lis l'alerte dans la boîte de test, sur `http://localhost:8025`.
4. Relance le serveur avec `docker compose start sftp-test`, puis clique sur « Réessayer ».

## Comment ça marche

```mermaid
flowchart LR
    UI[Navigateur] --> API[API FastAPI]
    API --> DB[(PostgreSQL)]
    API --> Q[Redis]
    B[Celery Beat] -->|toutes les 5 s : quels envois sont à lancer ?| Q
    Q --> W[Worker Celery]
    W --> DB
    W <--> S[Serveur SFTP]
    W <--> A[Azure Blob Storage]
    W -->|échec ou retard| M[E-mail]
```

| Problème | Choix |
|---|---|
| Deux planificateurs pourraient lancer le même envoi. | Chaque envoi programmé est verrouillé en base (`FOR UPDATE SKIP LOCKED`). Le lancement et la date du suivant sont enregistrés ensemble. |
| Un worker peut mourir en plein envoi. | Il signale en base qu'il est vivant toutes les 10 secondes. Sans signal depuis 60 secondes, l'envoi est repris, trois fois au maximum. |
| Un fichier peut arriver abîmé. | Son empreinte SHA-256 est recalculée à l'arrivée. Si le serveur interdit la relecture, l'envoi est affiché comme non vérifié. |
| « 8 h » change avec l'heure d'été. | L'heure est gardée avec son fuseau, et chaque date de départ est recalculée. |
| Deux envois pourraient s'attendre l'un l'autre. | La boucle est refusée à l'enregistrement. |
| Un compte pourrait lire les fichiers d'un autre. | Chaque requête filtre sur le propriétaire. Un test parcourt toutes les routes avec un second compte. |
| Un utilisateur pourrait viser le réseau interne. | Seules les adresses publiques sont acceptées. L'adresse vérifiée est celle qui sert à se connecter. |
| Un serveur pourrait se faire passer pour un autre. | Sa clé est enregistrée à la première connexion, puis exigée avant d'envoyer le mot de passe. |
| Les mots de passe des serveurs sont sensibles. | Ils sont chiffrés en base et ne sont jamais renvoyés au navigateur. |

## Limites connues

- La première connexion à un serveur SFTP est crue sur parole. L'empreinte s'affiche au test, pour la comparer si on l'a reçue.
- Rien ne limite le nombre de comptes, d'envois ou l'espace utilisé : à ajouter avant une mise en ligne publique.
- L'alerte de retard ne concerne que les envois déjà partis. Un envoi bloqué est cité dans l'alerte de celui qui le bloque.
- Les colonnes ajoutées à la base le sont au démarrage, sans outil de migration.

## Réglages et tests

Les réglages facultatifs sont décrits dans `.env.example`. Pour ajouter un serveur de ton réseau local, il faut `ALLOW_PRIVATE_HOSTS=true`. Les secrets sont générés dans `data/` au premier démarrage : si tu perds ce dossier, il faudra enregistrer à nouveau tes lieux.

La documentation de l'API est sur `http://localhost:8000/docs`.

Les tests ont besoin des services lancés :

```bash
docker compose exec api pytest
```
