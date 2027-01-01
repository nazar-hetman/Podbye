Podbye — lokale Datenträgeranalyse und Bereinigung

WAS INSTALLIERT WIRD
  Podbye hat keinen Cloud-Dienst und sendet keine Telemetrie. Analyse und
  Bereinigung laufen auf diesem Computer und brauchen weder ein Konto noch
  eine Internetverbindung.

  Die KI kann auf diesem Computer laufen, oder Sie richten einen KI-Server
  wie Ollama auf einem anderen eigenen Computer in Ihrem privaten lokalen
  Netzwerk ein. Podbye nutzt keine öffentlichen KI-Dienste. Wenn Sie einen
  KI-Server im lokalen Netzwerk wählen, werden die für die KI-Analyse
  nötigen Angaben über Ihr Netzwerk an diesen Server gesendet.

BEVOR SIE BEGINNEN
  Podbye ist Beta-Software, die Dateien verschiebt. Die Bereinigung nutzt
  standardmäßig den Windows-Papierkorb, sodass sich Elemente
  wiederherstellen lassen. Das Leeren des Papierkorbs ist ein freiwilliger,
  eigens bestätigter Schritt, der endgültig ist und nicht rückgängig gemacht
  werden kann. Ist der Papierkorb ausgeschaltet, zu klein oder lassen sich
  seine Einstellungen nicht prüfen, überspringt Podbye das Element. Das
  Programm fordert ausdrücklich das Verschieben in den Papierkorb an und
  lehnt endgültiges Löschen ab. In einer eigenen Abfrage können Sie
  erlauben, auf dem Datenträger verbliebene Elemente endgültig zu löschen.
  Das kann nicht rückgängig gemacht werden. Sichern Sie alles, was Sie nicht
  verlieren dürfen, wie bei jedem Programm, das mit Ihren Dateien arbeitet.

LIZENZIERUNG
  Podbye ist freie Software: Sie dürfen es unter der GNU General Public
  License, Version 3 oder (nach Ihrer Wahl) einer späteren Version, nutzen,
  weitergeben und ändern. Es gibt keine Gewährleistung. Der Quellcode steht
  unter https://github.com/nazar-hetman/Podbye

  Enthalten sind Python, Qt, pywin32, psutil und drei freie Schriften unter
  ihren jeweiligen Lizenzen. Die vollständigen Texte werden mit dem Programm
  installiert und sind im Startmenü verknüpft.

  Passende Qt/PySide-Quellarchive liegen den Downloads der Veröffentlichung
  bei; wie Sie den Quellcode erhalten und die Bibliotheken ersetzen, steht
  in _internal/DEPENDENCY-SOURCES.md.
