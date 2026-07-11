// Minimal RED4ext plugin: its only job is to launch bridge_launcher.ps1 when
// the game loads, so the Yandex Music bridge starts automatically with the
// game with zero manual steps.
//
// This exists because CET's Lua mods run in a sandbox that has no
// os.execute/os.getenv and chroots io.open to the mod's own folder - Lua
// mods cannot spawn processes at all (see init.lua). RED4ext plugins are
// native DLLs loaded unsandboxed by the game itself, so they can.
//
// Deliberately as small as possible and deliberately NOT linking the full
// RED4ext.SDK (RTTI/CName/GameApplication/etc.): none of that is needed to
// just spawn a process on load, and pulling it in only adds surface area
// that could break compilation or, worse, loading in-game. Only the plugin
// ABI headers are included; RED4ext::v1::Sdk is used as an opaque forward
// declaration since we never dereference it.
//
// Uses the "*_COMPAT_0" / "*_COMPAT_0_5_0" values for Supports()/sdk on
// purpose: RED4ext.SDK moved to this versioned v1 API very recently (see
// SDK CHANGELOG.md), so older RED4ext.dll builds players may still have
// installed only understand the pre-v1 API/SDK version numbers. The compat
// macros are the SDK's own documented way to stay loadable by those too.

// Common.hpp must come first: it's what defines RED4EXT_HEADER_ONLY, which
// the other Api/v1 headers check (via #ifdef, evaluated once due to header
// guards) to decide whether to pull in their inline implementations.
#include <RED4ext/Common.hpp>

#include <RED4ext/Api/ApiVersion.hpp>
#include <RED4ext/Api/v1/EMainReason.hpp>
#include <RED4ext/Api/v1/PluginHandle.hpp>
#include <RED4ext/Api/v1/PluginInfo.hpp>
#include <RED4ext/Api/v1/Runtime.hpp>
#include <RED4ext/Api/v1/Version.hpp>

#include <windows.h>
#include <shlwapi.h>

#include <string>

namespace RED4ext::v1
{
struct Sdk; // opaque: this plugin never dereferences it
}

namespace
{
void LaunchBridge()
{
    wchar_t moduleDir[MAX_PATH]{};
    GetModuleFileNameW(nullptr, moduleDir, MAX_PATH); // path to Cyberpunk2077.exe

    // Cyberpunk2077.exe lives in <game>\bin\x64\. The launcher script ships
    // at <game>\bin\x64\plugins\cyber_engine_tweaks\mods\YandexMusicRadio\.
    PathRemoveFileSpecW(moduleDir); // -> <game>\bin\x64

    std::wstring scriptPath = moduleDir;
    scriptPath += LR"(\plugins\cyber_engine_tweaks\mods\YandexMusicRadio\bridge_launcher.ps1)";

    if (GetFileAttributesW(scriptPath.c_str()) == INVALID_FILE_ATTRIBUTES)
        return; // mod not installed / different layout, nothing to do

    std::wstring commandLine =
        LR"(powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ")" + scriptPath + L"\"";

    STARTUPINFOW startupInfo{sizeof(STARTUPINFOW)};
    PROCESS_INFORMATION processInfo{};

    // CreateProcessW may write into the command line buffer, so it must be
    // mutable.
    if (CreateProcessW(nullptr, commandLine.data(), nullptr, nullptr, FALSE, CREATE_NO_WINDOW, nullptr, nullptr,
                        &startupInfo, &processInfo))
    {
        CloseHandle(processInfo.hThread);
        CloseHandle(processInfo.hProcess);
    }
}
} // namespace

RED4EXT_C_EXPORT bool RED4EXT_CALL Main(RED4ext::v1::PluginHandle, RED4ext::v1::EMainReason aReason,
                                         const RED4ext::v1::Sdk*)
{
    if (aReason == RED4ext::v1::EMainReason::Load)
        LaunchBridge();

    return true;
}

RED4EXT_C_EXPORT void RED4EXT_CALL Query(RED4ext::v1::PluginInfo* aInfo)
{
    aInfo->name = L"YandexMusicRadioLauncher";
    aInfo->author = L"YandexMusicRadio mod";
    aInfo->version = RED4EXT_V1_SEMVER(1, 0, 0);
    aInfo->runtime = RED4EXT_V1_RUNTIME_VERSION_INDEPENDENT;
    aInfo->sdk = RED4EXT_V1_SDK_VERSION_1_0_0_COMPAT_0_5_0;
}

RED4EXT_C_EXPORT uint32_t RED4EXT_CALL Supports()
{
    return RED4EXT_API_VERSION_1_COMPAT_0;
}
