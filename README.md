# BridgeOps


![status](https://img.shields.io/badge/status-en%20d%C3%A9veloppement-yellow)
![CI](https://github.com/JustBarry6/bridgeops/actions/workflows/ci.yml/badge.svg)

BridgeOps est un petit projet personnel pour orchestrer des transferts de fichiers. L’idée est simple: prendre un fichier source, l’envoyer vers une destination, garder l’historique, et repartir proprement en cas d’échec.

## Ce que fait le projet

- envoie un fichier déposé dans le navigateur, ou déjà présent sur un serveur
- vérifie à l’arrivée que le fichier est identique à l’original
- explique un échec en français et permet de réessayer
- lance l’exécution en asynchrone via Redis + Celery
- enregistre un log par tentative
- retente automatiquement en cas d’échec
- reprend un transfert abandonné si le worker s’arrête brutalement
- limite les sources locales à un seul dossier du serveur
- gère deux types de destination: SFTP et Azure Blob Storage
- chiffre les credentials en base

## Architecture

```mermaid
flowchart TD
	UI[Client / dashboard Jinja2] --> API[API FastAPI]
	API --> DB[(PostgreSQL)]
	API --> Q[Redis / broker]
	Q --> W[Worker Celery]
	W --> SFTP[SFTP test / serveur distant]
	W --> AZ[Azure Blob Storage / Azurite]
	W --> DB
```

| Brique | Techno |
|---|---|
| API | FastAPI |
| Authentification | JWT |
| Asynchrone | Redis + Celery |
| Base de données | PostgreSQL |
| Stockage fichiers | SFTP, Azure Blob Storage |
| Dév local | Azurite, conteneur SFTP de test |
| Frontend | Jinja2 + HTML |
| Conteneurisation | Docker Compose |
| Tests | Pytest |
| CI | GitHub Actions |

## Pourquoi ces choix

J’ai choisi FastAPI pour rester sur un backend léger, lisible et bien adapté à l’async.

Celery + Redis permet de gérer les tâches longues et les retries sans bricolage maison.

PostgreSQL colle bien au modèle du projet: transferts, historique et credentials sont des données relationnelles.

Pour les credentials, j’utilise `Fernet` parce que c’est simple à mettre en place pour un projet portfolio. En production, l’évolution logique serait plutôt un vrai gestionnaire de secrets.

Azurite et le serveur SFTP de test servent à bosser localement sans dépendre d’un service externe.

Pendant un transfert, le worker enregistre un signal en base toutes les 10 secondes. Celery Beat vérifie toutes les 30 secondes les transferts en cours et relance ceux dont le signal a plus de 60 secondes, trois fois au maximum.

## Essayer

Il faut seulement Docker Desktop. Il n’y a rien à configurer.

```bash
docker compose up --build --wait
```

1. Ouvre `http://localhost:8000` et clique sur « Essayer sans compte ».
2. Dépose un fichier, ou prends l’exemple proposé, puis clique sur « Envoyer ».
3. Suis les trois étapes : Reçu, Envoyé, Vérifié. BridgeOps relit le fichier à l’arrivée et compare son empreinte SHA-256 à l’original.

Pour voir BridgeOps se rattraper, coupe le serveur de démo avec `docker compose stop sftp-test`, envoie un fichier au « Serveur de démo », puis relance-le avec `docker compose start sftp-test`. BridgeOps réessaie pendant environ 35 secondes. Passé ce délai, l’envoi échoue et un bouton « Réessayer » apparaît.

Dans « Automatique », tu peux programmer un envoi chaque jour. S’il échoue, BridgeOps envoie un e-mail. En local, il arrive dans une boîte de test : `http://localhost:8025`.

Les réglages facultatifs sont décrits dans `.env.example`. Les secrets sont générés dans `data/` au premier démarrage : si tu perds ce dossier, il faudra enregistrer à nouveau tes destinataires.

Un fichier déposé est effacé de BridgeOps dès qu’il est arrivé. En cas d’échec, il est gardé pour pouvoir réessayer.

La documentation de l’API est sur `http://localhost:8000/docs`.

## Tests

```bash
pytest
```
