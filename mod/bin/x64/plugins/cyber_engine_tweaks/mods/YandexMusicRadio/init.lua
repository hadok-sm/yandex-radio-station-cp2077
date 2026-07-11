-- Yandex Music Radio: in-game settings for the bridge service (see bridge/).
--
-- CET sandboxes mod scripts: os.execute/os.getenv/io.popen don't exist, and
-- io.open only accepts paths relative to this mod's own folder (absolute
-- paths and "..\" are rejected outright). So this mod cannot launch the
-- bridge process or reach outside its own directory - it only reads/writes
-- state/status.json and state/commands/*.json, both inside this same folder.
-- The bridge itself has to be started some other way; see bridge_launcher.ps1
-- and scripts/install.ps1 in the repo (registers it to start with Windows).

local json = require("json")
local GameSession = require("GameSession") -- vendored from psiberx, MIT-ish reuse (see file header)

local WINDOW_TITLE = "Yandex Music Radio"
local STATUS_POLL_INTERVAL = 1.0

local statusPath = "state/status.json"
local commandsDir = "state/commands"

local overlayOpen = false
local pollAccumulator = 0.0
local status = nil -- last decoded status.json, or nil if unreadable
local commandCounter = 0

local function readStatus()
    local file = io.open(statusPath, "r")
    if not file then
        return nil
    end
    local content = file:read("*a")
    file:close()

    local ok, decoded = pcall(json.decode, content)
    if not ok then
        return nil
    end
    return decoded
end

-- Each command is its own file (state/commands/<id>.json), not a single
-- shared slot: with a single file, two commands issued within the same
-- ~150ms bridge poll interval (e.g. a quick pause immediately followed by a
-- resume) could clobber each other - whichever write landed second would
-- silently overwrite the first before the bridge ever read it, occasionally
-- losing a command entirely (observed: a lost "resume" left the radio
-- paused forever). Written to a .tmp file and renamed into place (CET's
-- sandboxed os.rename, scoped to this mod's own folder, is available even
-- though os.execute/os.getenv aren't) so the bridge never reads a
-- half-written file either.
local function sendCommand(action, extra)
    commandCounter = commandCounter + 1
    local id = os.time() * 1000 + commandCounter
    local command = { id = id, action = action }
    if extra then
        for k, v in pairs(extra) do
            command[k] = v
        end
    end

    local finalPath = commandsDir .. "/" .. id .. ".json"
    local tmpPath = finalPath .. ".tmp"

    local file = io.open(tmpPath, "w")
    if not file then
        return
    end
    file:write(json.encode(command))
    file:close()

    os.rename(tmpPath, finalPath)
end

-- ===================== Next/Previous hotkeys =====================
-- registerHotkey() must be called at the top level, not inside an event -
-- it registers the action with CET's own Bindings screen, where the player
-- assigns whichever physical key they want; this mod never hardcodes one.
local HOTKEY_NEXT = "YandexMusicRadio_NextTrack"
local HOTKEY_PREVIOUS = "YandexMusicRadio_PreviousTrack"

local hotkeyOk, hotkeyErr = pcall(function()
    registerHotkey(HOTKEY_NEXT, "Yandex Music: Next Track", function()
        sendCommand("next_track")
    end)
    registerHotkey(HOTKEY_PREVIOUS, "Yandex Music: Previous Track", function()
        sendCommand("previous_track")
    end)
end)
if not hotkeyOk then
    print("[YandexMusicRadio][Error] Could not register next/previous hotkeys: " .. tostring(hotkeyErr))
end

-- IsBound()/GetBind() are a newer CET addition for reading back which key is
-- currently bound to a given hotkey - not guaranteed to exist on every
-- installed CET version, so this is pcall-wrapped with a generic fallback
-- hint rather than erroring or just showing nothing.
local function describeHotkey(slug)
    local ok, bound = pcall(function()
        return IsBound ~= nil and IsBound(slug)
    end)
    if not ok or not bound then
        return nil
    end
    local ok2, key = pcall(GetBind, slug)
    if ok2 and key and key ~= "" then
        return key
    end
    return nil
end

local function hotkeyHintText()
    local nextKey = describeHotkey(HOTKEY_NEXT)
    local prevKey = describeHotkey(HOTKEY_PREVIOUS)
    if not nextKey and not prevKey then
        return "Bind Next/Previous in CET > Bindings"
    end
    local parts = {}
    if prevKey then table.insert(parts, "Prev: " .. prevKey) end
    if nextKey then table.insert(parts, "Next: " .. nextKey) end
    return table.concat(parts, "   ")
end

-- ===================== In-game HUD "Now Playing" display =====================
-- Same technique as the "Now Playing Display" mod (Scream81, Nexus #21570):
-- CET can instantiate ink widgets (inkText/inkHorizontalPanel) directly from
-- Lua and reparent them onto the game's own radio HUD widgets - no
-- redscript/WolvenKit decompilation needed. Confirmed from that mod's own
-- source: RadioExt only has a generic "Streaming" placeholder for
-- isStream=true stations (our case), so it can't show a real track title
-- for us - we supply that ourselves from status.json instead.
--
-- Unlike that mod, this is a plain persistent label (visible the whole
-- time our station is the active one), not tied to the vanilla station-
-- change flash/equalizer animation - simpler, and more directly "show what
-- is currently playing" than a brief notification would be.

local STATION_DISPLAY_NAME = "Yandex Music" -- must match radioExt/radios/YandexMusic/metadata.json's displayName

local radioExtMod = nil
local hudPocketPanel, hudPocketTrack, hudPocketHint = nil, nil, nil
local hudCarPanel, hudCarTrack, hudCarHint = nil, nil, nil

-- Everything below is wrapped in pcall: this all pokes at another mod's
-- internals and CET's ink reflection, neither of which this mod controls -
-- an error here must not be allowed to break onUpdate/onDraw for the rest
-- of the mod (a past bug elsewhere already showed how an uncaught error in
-- a per-frame callback can freeze the whole overlay).

local function isOurStationActive()
    if radioExtMod == nil or radioExtMod.radioManager == nil or radioExtMod.radioManager.managerV == nil then
        return false
    end
    local ok, data = pcall(function()
        return radioExtMod.radioManager.managerV:getActiveStationData()
    end)
    if not ok or data == nil then
        return false
    end
    return data.station == STATION_DISPLAY_NAME
end

local function createLabel(name, fontSize, color)
    local t = inkText.new()
    t:SetName(name)
    CName.add(name)
    t:SetText("")
    t:SetFontFamily("base\\gameplay\\gui\\fonts\\raj\\raj.inkfontfamily")
    t:SetFontStyle("Medium")
    t:SetFontSize(fontSize)
    t:SetOpacity(1.0)
    t:SetFitToContent(true)
    t:SetStyle(ResRef.FromName("base\\gameplay\\gui\\common\\main_colors.inkstyle"))
    t:BindProperty("tintColor", color)
    return t
end

local function createHudPanel(parent, panelName, trackName, hintName)
    local panel = inkHorizontalPanel.new()
    panel:SetName(panelName)
    CName.add(panelName)
    panel:SetAnchor(inkEAnchor.BottomLeft)
    panel:SetAnchorPoint(0, 1)
    panel:SetHAlign(inkEHorizontalAlign.Left)
    panel:SetVAlign(inkEVerticalAlign.Bottom)
    panel:SetFitToContent(true)
    panel:SetMargin(75, 0, 0, 30) -- 75: below the radio icon, matching Now Playing Display's own convention
    panel:Reparent(parent)

    local track = createLabel(trackName, 22, "MainColors.White")
    track:SetMargin(0, 0, 10, 0)
    track:Reparent(panel)

    -- Smaller hint label showing the bound Next/Previous keys (or a
    -- fallback telling the player where to bind them), right next to the
    -- track title so it's visible without opening the CET overlay at all.
    local hint = createLabel(hintName, 14, "MainColors.White")
    hint:SetMargin(0, 0, 10, 0)
    hint:Reparent(panel)

    return panel, track, hint
end

-- Observe() (unlike registerForEvent) hooks a native game/Codeware class by
-- name right away, synchronously, when this line runs - if that class isn't
-- found (wrong name for this game/CET/Codeware version, or Codeware isn't
-- installed at all - the reference mod this technique is based on explicitly
-- requires Codeware 1.13+), Observe() itself throws immediately. Since this
-- runs at the top level of the whole mod file, an uncaught error here previously
-- took the *entire* mod down ("Mod YandexMusicRadio failed to load!") - the
-- bridge settings UI, everything - not just this HUD feature. Wrapped
-- in pcall so a failure here only disables the HUD display and logs why,
-- leaving the rest of the mod working exactly as before this feature existed.
local hudHookOk, hudHookErr = pcall(function()
    Observe("HotkeysWidgetController", "OnPlayerAttach", function(this)
        local ok, parent = pcall(function()
            return this:GetRootCompoundWidget():GetWidget("mainCanvas")
        end)
        if ok and parent ~= nil then
            local okCreate, a, b, c = pcall(
                createHudPanel, parent, "YandexMusicNowPlaying", "YandexMusicTrack", "YandexMusicHotkeyHint"
            )
            if okCreate then
                hudPocketPanel, hudPocketTrack, hudPocketHint = a, b, c
            end
        end
    end)

    Observe("HotkeyConsumableWidgetController", "OnPlayerAttach", function(this)
        local ok, parent = pcall(function()
            return this:GetRootCompoundWidget()
        end)
        if ok and parent ~= nil then
            local okCreate, a, b, c = pcall(
                createHudPanel, parent, "YandexMusicNowPlayingCar", "YandexMusicTrackCar", "YandexMusicHotkeyHintCar"
            )
            if okCreate then
                hudCarPanel, hudCarTrack, hudCarHint = a, b, c
            end
        end
    end)
end)
if not hudHookOk then
    print(
        "[YandexMusicRadio][Error] Could not hook the in-game HUD display, "
            .. "skipping it (missing/incompatible Codeware, or a different game/CET version): "
            .. tostring(hudHookErr)
    )
end

-- Pausing the game (ESC menu, photo mode, tutorial popups - see
-- GameSession.lua) should pause the radio too: the bridge keeps running as
-- a separate process and has no idea the game froze, so without this it
-- would keep advancing/pacing audio in the background the whole time the
-- game is paused - on resume, playback would have silently jumped ahead by
-- however long the pause lasted instead of picking up where it left off.
-- GameSession.OnPause/OnResume themselves call Observe() under the hood
-- (same caveat as the HUD hooks above), so this is pcall-wrapped too.
local pauseHookOk, pauseHookErr = pcall(function()
    GameSession.OnPause(function()
        sendCommand("pause")
    end)
    GameSession.OnResume(function()
        sendCommand("resume")
    end)
end)
if not pauseHookOk then
    print("[YandexMusicRadio][Error] Could not hook game pause/resume, skipping it: " .. tostring(pauseHookErr))
end

local function updateHud()
    local ok, err = pcall(function()
        local active = isOurStationActive()
        local trackText = ""
        if active and status ~= nil and status.now_playing ~= nil then
            trackText = status.now_playing.display_name or ""
        end
        local visible = active and trackText ~= ""
        local hintText = visible and hotkeyHintText() or ""

        if hudPocketPanel ~= nil then
            hudPocketPanel:SetVisible(visible)
            if hudPocketTrack then hudPocketTrack:SetText(trackText) end
            if hudPocketHint then hudPocketHint:SetText(hintText) end
        end
        if hudCarPanel ~= nil then
            hudCarPanel:SetVisible(visible)
            if hudCarTrack then hudCarTrack:SetText(trackText) end
            if hudCarHint then hudCarHint:SetText(hintText) end
        end
    end)
    -- Swallowed on purpose (see the pcall comment above) - just logged so a
    -- regression here shows up somewhere instead of silently doing nothing.
    if not ok then
        print("[YandexMusicRadio][Error] updateHud failed: " .. tostring(err))
    end
end

-- ===================== End of HUD display =====================

registerForEvent("onInit", function()
    status = readStatus()
    radioExtMod = GetMod("radioExt")
end)

registerForEvent("onOverlayOpen", function()
    overlayOpen = true
end)

registerForEvent("onOverlayClose", function()
    overlayOpen = false
end)

registerForEvent("onUpdate", function(delta)
    -- Polled regardless of whether the CET debug overlay is open: the
    -- in-game HUD "now playing" widget (below) needs fresh data while
    -- actually driving/walking, which is the normal case, not just while
    -- the settings window happens to be open.
    pollAccumulator = pollAccumulator + delta
    if pollAccumulator >= STATUS_POLL_INTERVAL then
        pollAccumulator = 0.0
        status = readStatus()
        updateHud()
    end
end)

local function drawUnauthorized()
    if status.error then
        ImGui.TextColored(1.0, 0.4, 0.4, 1.0, "Error: " .. status.error)
    end

    if status.device_auth then
        ImGui.Text("Open this link in your browser and enter the code:")
        -- ImGui has no native hyperlink widget, so this is a button whose
        -- label is the URL itself - clicking it asks the bridge (a normal
        -- unsandboxed process) to open it with the OS default browser via
        -- webbrowser.open(), instead of leaving the player to copy/paste
        -- inert text.
        if ImGui.Button(status.device_auth.verification_url) then
            sendCommand("open_url", { url = status.device_auth.verification_url })
        end
        ImGui.SameLine()
        if ImGui.Button("Copy link") then
            ImGui.SetClipboardText(status.device_auth.verification_url)
        end

        ImGui.Text("Code: " .. status.device_auth.user_code)
        ImGui.SameLine()
        if ImGui.Button("Copy code") then
            ImGui.SetClipboardText(status.device_auth.user_code)
        end

        if ImGui.Button("Cancel") then
            sendCommand("cancel_device_auth")
        end
        return
    end

    ImGui.Text("Not connected to Yandex Music.")
    if ImGui.Button("Get sign-in code") then
        sendCommand("start_device_auth")
    end
end

local function drawAuthorized()
    ImGui.Text("Connected as " .. (status.account_login or "unknown"))
    if ImGui.Button("Log out") then
        sendCommand("logout")
    end

    ImGui.Separator()
    ImGui.Text("Playback")
    if ImGui.Button("<< Previous") then
        sendCommand("previous_track")
    end
    ImGui.SameLine()
    if ImGui.Button("Next >>") then
        sendCommand("next_track")
    end
    ImGui.Text(hotkeyHintText())

    ImGui.Separator()
    ImGui.Text("Source")

    local source = status.queue_source or "wave"
    if ImGui.RadioButton("My Wave", source == "wave") and source ~= "wave" then
        sendCommand("set_queue_source", { source = "wave" })
    end
    ImGui.SameLine()
    if ImGui.RadioButton("Playlist", source == "playlist") and source ~= "playlist" then
        local playlists = status.available_playlists or {}
        local firstId = playlists[1] and playlists[1].id or nil
        sendCommand("set_queue_source", { source = "playlist", playlist_id = firstId })
    end

    if source == "wave" then
        local stations = status.available_stations or {}
        local currentTitle = "My Wave (default)"
        if status.station_id then
            currentTitle = "Select a wave"
            for _, s in ipairs(stations) do
                if s.id == status.station_id then
                    currentTitle = s.title
                end
            end
        end

        if ImGui.BeginCombo("##station", currentTitle) then
            for _, s in ipairs(stations) do
                local selected = s.id == status.station_id
                if ImGui.Selectable(s.title, selected) then
                    sendCommand("set_queue_source", { source = "wave", station_id = s.id })
                end
            end
            ImGui.EndCombo()
        end
    end

    if source == "playlist" then
        local playlists = status.available_playlists or {}
        local currentTitle = "Select a playlist"
        for _, p in ipairs(playlists) do
            if p.id == status.playlist_id then
                currentTitle = p.title
            end
        end

        if ImGui.BeginCombo("##playlist", currentTitle) then
            for _, p in ipairs(playlists) do
                local selected = p.id == status.playlist_id
                if ImGui.Selectable(p.title, selected) then
                    sendCommand("set_queue_source", { source = "playlist", playlist_id = p.id })
                end
            end
            ImGui.EndCombo()
        end
    end

    ImGui.Separator()
    if status.now_playing then
        ImGui.Text("Now playing: " .. status.now_playing.display_name)
    else
        ImGui.Text("Now playing: -")
    end
end

registerForEvent("onDraw", function()
    if not overlayOpen then
        return
    end

    if ImGui.Begin(WINDOW_TITLE) then
        if status == nil then
            ImGui.Text("Bridge not detected yet - should start automatically")
            ImGui.Text("within a few seconds of the game loading (longer on")
            ImGui.Text("first run, it also unpacks its runtime).")
            ImGui.Text("Still nothing after ~30s? See docs/SETUP.md diagnostics.")
        elseif status.authorized then
            drawAuthorized()
        else
            drawUnauthorized()
        end
    end
    ImGui.End()
end)

return {}
