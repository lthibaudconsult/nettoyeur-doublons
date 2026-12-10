# Nettoyeur de doublons

Petit utilitaire Windows qui fait de la place sur les disques en repérant :

- **les fichiers en double**, comparés sur leur contenu (et non sur leur nom) ;
- **les archives déjà extraites** : les `.zip` dont tout le contenu est déjà présent à côté, avec la même taille.

Rien n'est supprimé sans clic et confirmation, et tout part à la **corbeille Windows**.

## Fonctionnement

- **Analyse** de tous les disques fixes, que l'on coche ou décoche. Les dossiers système et de développement sont ignorés (Windows, Program Files, AppData, `node_modules`, `.git`, environnements Python, Steam…).
- **Onglet Doublons** : les fichiers identiques sont regroupés, les groupes qui libèrent le plus de place en premier. La **sélection automatique** garde une copie par groupe, de préférence celle qui n'est ni dans Téléchargements, ni sur le Bureau, ni nommée « - copie ». Filtre par chemin possible.
- **Onglet Archives déjà extraites** : chaque `.zip` est ouvert et comparé au dossier voisin ; seuls ceux qui sont complets à 98 % ou plus sont marqués « extrait ». Pour les `.7z` et `.rar`, seule la présence d'un dossier du même nom est détectée : ils apparaissent comme « probable », sans être cochés.
- **Double-clic** sur une ligne pour ouvrir le fichier dans l'Explorateur.
- Seuil de taille minimale réglable (1 Mo par défaut) et bouton **Arrêter** pendant l'analyse.

## Sécurités

- Impossible de cocher toutes les copies d'un même fichier.
- Juste avant la suppression, chaque doublon est **revérifié octet par octet** contre la copie conservée.
- Envoi à la corbeille uniquement : la place n'est réellement libérée qu'une fois la corbeille vidée.

## Installation

Python 3 pour Windows (avec Tkinter, inclus dans l'installeur officiel). Aucune dépendance externe.

Double-cliquer sur **`Lancer le nettoyeur.bat`**, ou lancer `NettoyeurDisques.pyw` directement.

## Licence

MIT — voir [LICENSE](LICENSE).
