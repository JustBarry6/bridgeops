"""Traduit une erreur technique en explication utile, et dit si réessayer a un sens."""

import socket
from dataclasses import dataclass
from enum import Enum

import paramiko
from azure.core.exceptions import ClientAuthenticationError, HttpResponseError
from cryptography.fernet import InvalidToken

from app.connectors.network import AddressNotAllowedError
from app.connectors.sftp import HostKeyChangedError
from app.core.paths import PathNotAllowedError


class Stage(Enum):
    PREPARATION = "preparation"
    SOURCE = "source"
    DESTINATION = "destination"


class NoMatchingFileError(FileNotFoundError):
    """Aucun fichier du dossier source ne correspond au filtre."""

    def __init__(self, pattern: str):
        super().__init__(f"No file matching {pattern!r}")
        self.pattern = pattern


class IntegrityMismatchError(Exception):
    """Le fichier relu à destination diffère de l'original."""


@dataclass(frozen=True)
class Explanation:
    message: str
    retryable: bool


def explain(exc: Exception, stage: Stage, server_name: str) -> Explanation:
    if isinstance(exc, IntegrityMismatchError):
        return Explanation(f"Le fichier arrivé sur « {server_name} » est différent de l'original.", True)
    if isinstance(exc, PathNotAllowedError):
        return Explanation("Ce fichier est en dehors du dossier autorisé.", False)
    if isinstance(exc, AddressNotAllowedError):
        return Explanation(
            f"L'adresse de « {server_name} » n'est pas autorisée. "
            "Seuls les serveurs publics et les comptes Azure le sont.",
            False,
        )
    if isinstance(exc, HostKeyChangedError):
        return Explanation(
            f"« {server_name} » n'a plus la même identité, rien n'a été envoyé. S'il a vraiment été "
            "remplacé, accepte sa nouvelle identité dans « Lieux ». Sinon, quelqu'un se fait "
            "peut-être passer pour lui.",
            False,
        )
    if isinstance(exc, InvalidToken):
        return Explanation(
            f"Les identifiants de « {server_name} » ne sont plus lisibles. Enregistre-les à nouveau.", False
        )
    if isinstance(exc, (paramiko.AuthenticationException, ClientAuthenticationError)) or (
        isinstance(exc, HttpResponseError) and exc.status_code in (401, 403)
    ):
        return Explanation(
            f"« {server_name} » a refusé les identifiants. Vérifie-les dans « Lieux ».", False
        )
    if isinstance(exc, NoMatchingFileError):
        missing = "Aucun fichier" if exc.pattern == "*" else f"Pas de fichier « {exc.pattern} »"
        return Explanation(f"{missing} dans « {server_name} ».", False)
    if isinstance(exc, FileNotFoundError):
        if stage is Stage.DESTINATION:
            return Explanation(f"Le dossier de destination est introuvable sur « {server_name} ».", False)
        return Explanation("Le fichier à envoyer est introuvable.", False)
    if isinstance(exc, PermissionError):
        action = "l'écriture dans ce dossier" if stage is Stage.DESTINATION else "la lecture de ce fichier"
        return Explanation(f"« {server_name} » refuse {action}.", False)
    if isinstance(exc, HttpResponseError) and exc.status_code and 400 <= exc.status_code < 500:
        return Explanation(
            f"« {server_name} » a refusé la demande. Vérifie le nom du conteneur.",
            False,
        )
    if isinstance(exc, socket.gaierror):
        return Explanation(
            f"L'adresse de « {server_name} » est introuvable. Elle contient une erreur, ou le serveur est éteint.",
            True,
        )
    if isinstance(exc, (ConnectionRefusedError, TimeoutError)):
        return Explanation(
            f"« {server_name} » ne répond pas. Le serveur est éteint, ou son adresse ou son port est faux.", True
        )
    if isinstance(exc, ValueError) and stage is Stage.DESTINATION:
        return Explanation(f"Les informations de connexion de « {server_name} » sont mal écrites.", False)
    if stage is Stage.PREPARATION:
        return Explanation("BridgeOps n'a pas pu préparer cet envoi.", True)
    return Explanation(f"« {server_name} » ne répond pas ou a coupé la connexion.", True)
