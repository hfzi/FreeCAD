# SPDX-License-Identifier: LGPL-2.1-or-later
import FreeCAD as App
from freecam_restore import FreeCAMRestoreObserver
_freecam_restore_observer=FreeCAMRestoreObserver()
App.addDocumentObserver(_freecam_restore_observer)
