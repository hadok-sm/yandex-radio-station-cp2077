This folder holds runtime state exchanged between init.lua and the bridge
process (status.json, commands.json, token.json, bridge.pid, bridge.log).
Shipped with a placeholder file so the folder exists even before the bridge
has run for the first time - CET's sandboxed io.open cannot create missing
directories on its own.
