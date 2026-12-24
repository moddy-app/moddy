"""
Configurations UI pour les modules de serveur
Ce package contient les interfaces de configuration pour chaque module
"""

from .welcome_config import WelcomeConfigView
from .starboard_config import StarboardConfigView

__all__ = ['WelcomeConfigView', 'StarboardConfigView']
