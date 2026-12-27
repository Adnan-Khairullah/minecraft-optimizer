# How it works

```
Minecraft Optimizer.exe  (launcher.cs)
  └─ runtime/pythonw.exe app/app.py      a private copy of Python
       ├─ web server on 127.0.0.1        app.py
       │    └─ scan, apply, undo         optimizer.py
       └─ Edge or Chrome window          index.html
```

| File | Job |
|---|---|
| `launcher.cs` | Starts the packed Python and shows a message if that fails |
| `app.py` | Local web server, and the window it is shown in |
| `optimizer.py` | Everything that reads or changes the PC. Can be used without the page |
| `index.html` | The page |
| `build.py` | Runs the tests, then makes the program folder and the zip |

## A scan

1. `open_instance` works out the game version and mod loader from Prism's files, CurseForge's file, the game log or the launcher's version name. It refuses any loader but Fabric.
2. `read_mods` opens each jar and reads its id, version and needs.
3. `read_pc` asks Windows for the hardware. `read_logs` looks at recent sessions and crashes.
4. The `*_rules` functions turn all that into findings. `WANTED` is the list of performance mods, where `a|b` means "b if a has no build for this version".

## Applying and undoing

Mods are downloaded together, each file once, but checked and moved into `mods` one by one. A mod that fails its check doesn't stop the others.

The page sends only the ids of ticked findings. The server looks up the actual edits in its own last scan, so a page can never make it write something else.

`record.json` is saved in the backup folder before the first real file changes. Each edit stores the old and new value. Undo restores a value only if it still equals the new one, which is how your own later changes survive.

Settings files are edited one value at a time, never rewritten, so comments and unknown settings stay as they were.

## Safety

- The server listens on `127.0.0.1`, checks the `Host` header, and needs a random token that only its own page has. Other websites can't use it.
- Mods are downloaded only from `cdn.modrinth.com` and must match Modrinth's SHA-512 checksum.
- Nothing is applied or undone while Minecraft or its launcher is open.

## Known limits

- If a mod renames a setting, its rule is skipped without a message.
- The list of mods is fixed. A new performance mod has to be added to `WANTED`.
