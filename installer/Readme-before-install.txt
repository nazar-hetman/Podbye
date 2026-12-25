Podbye — local disk analysis and cleanup

WHAT THIS INSTALLS
  Podbye has no cloud service and sends no telemetry. Analysis and cleanup run
  on this computer and do not need an account or internet connection.

  AI can run on this computer, or you may configure an AI runtime on another
  computer you own on your private local network, such as Ollama. Podbye does
  not use public AI endpoints. If you choose a private-LAN AI server,
  information needed for AI analysis is sent to that server over your local
  network.

BEFORE YOU START
  Podbye is beta software that moves files. Cleanup uses the Windows Recycle
  Bin by default, so items can be restored. Emptying the Recycle Bin is an
  optional, separately confirmed permanent action and cannot be undone. If
  Windows' Recycle Bin policy is disabled, too small or cannot be verified,
  Podbye skips the item. It requests recycling explicitly and refuses
  permanent-delete callbacks. A separate confirmation may let you permanently
  delete eligible items left on disk. That action cannot be undone. Back up
  anything you cannot lose, as you would with any tool that touches your files.

LICENSING
  Podbye is free software: you may use, share and change it under the GNU
  General Public License, version 3 or (at your option) any later version. It
  comes with no warranty. The source code is at
  https://github.com/nazar-hetman/Podbye
  It includes Python, Qt, pywin32, psutil and three open fonts under their own
  licenses. The full texts are installed alongside the program and linked in
  the Start Menu.
  Matching Qt/PySide source archives accompany the release downloads; see
  _internal/DEPENDENCY-SOURCES.md for source access and replacement instructions.
