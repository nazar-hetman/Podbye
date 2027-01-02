Podbye — analyse et nettoyage du disque en local

CE QUI EST INSTALLÉ
  Podbye n’a pas de service cloud et n’envoie aucune télémétrie. L’analyse
  et le nettoyage se font sur cet ordinateur et ne demandent ni compte ni
  connexion Internet.

  L’IA peut fonctionner sur cet ordinateur, ou vous pouvez configurer un
  serveur d’IA, comme Ollama, sur un autre de vos ordinateurs dans votre
  réseau local privé. Podbye n’utilise aucun service d’IA public. Si vous
  choisissez un serveur d’IA du réseau local, les informations nécessaires à
  l’analyse lui sont envoyées par votre réseau.

AVANT DE COMMENCER
  Podbye est un logiciel en version bêta qui déplace des fichiers. Le
  nettoyage utilise par défaut la Corbeille de Windows, les éléments peuvent
  donc être restaurés. Vider la Corbeille est une action facultative,
  confirmée séparément, définitive et irréversible. Si la Corbeille est
  désactivée, trop petite ou si ses réglages ne peuvent pas être vérifiés,
  Podbye ignore l’élément. Le programme demande explicitement l’envoi vers
  la Corbeille et refuse la suppression définitive. Une question séparée
  peut vous permettre de supprimer définitivement les éléments restés sur le
  disque. Cette action est irréversible. Sauvegardez tout ce que vous ne
  pouvez pas perdre, comme avec tout logiciel qui touche à vos fichiers.

LICENCE
  Podbye est un logiciel libre : vous pouvez l’utiliser, le partager et le
  modifier selon la GNU General Public License, version 3 ou (à votre choix)
  toute version ultérieure. Il est fourni sans garantie. Le code source se
  trouve sur https://github.com/nazar-hetman/Podbye

  Il comprend Python, Qt, pywin32, psutil et trois polices libres, chacun
  sous sa propre licence. Les textes complets sont installés avec le
  programme et accessibles depuis le menu Démarrer.

  Les archives source de Qt/PySide correspondantes accompagnent les
  téléchargements de la version ; _internal/DEPENDENCY-SOURCES.md explique
  comment obtenir le code et remplacer les bibliothèques.
