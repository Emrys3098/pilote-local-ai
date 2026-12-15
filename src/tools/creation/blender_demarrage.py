"""Lancé par Blender (--python) : charge le module « Blender MCP » et démarre son serveur TCP
(port 9876) sans clic manuel. Sans fenêtre (-b), Blender n'a pas de boucle d'événements :
on fait tourner nous-mêmes la fonction que le module appelle normalement par minuteur."""
import importlib.util
import time

import bpy

ADDON = "/home/user/scripts/blender-mcp/repo/addon.py"
spec = importlib.util.spec_from_file_location("blender_mcp_addon", ADDON)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
try:
    mod.register()
except Exception as exc:  # déjà enregistré (module aussi installé dans les préférences)
    print("[demarrage] register:", exc)
mod._start_server("127.0.0.1", 9876)

if bpy.app.background:
    while True:
        mod._process_server_requests()
        time.sleep(0.02)
