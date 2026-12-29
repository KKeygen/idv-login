#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# This installer contains only the trusted manifest, never application payloads.
set -euo pipefail
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
BUNDLED_MANIFEST_B64=""
STAGE=""
cleanup() { [ -z "$STAGE" ] || rm -rf -- "$STAGE"; }
trap cleanup EXIT
fail() { printf '安装失败：%s\n' "$1" >&2; exit 1; }
field() { /usr/bin/plutil -extract "$1" raw -o - "$MANIFEST"; }
sha256() { /usr/bin/shasum -a 256 "$1" | /usr/bin/awk '{print $1}'; }
verify_file() {
    [ -f "$1" ] || fail "文件缺失：$(basename "$1")"
    [ "$(sha256 "$1")" = "$2" ] || fail "校验失败：$(basename "$1")"
}

[ -n "$BUNDLED_MANIFEST_B64" ] || fail "这是安装器模板，请使用发布流程生成的 run-mac-staging.sh"
[ "$(uname -s)" = Darwin ] || fail "此安装器仅支持 macOS"
[ "$(id -u)" -eq 0 ] || exec /usr/bin/sudo -- /bin/bash "$0" "$@"
[ -n "${SUDO_UID:-}" ] && [ "$SUDO_UID" -ne 0 ] || fail "请从普通用户的终端运行安装器"
[ "$(/usr/sbin/sysctl -n hw.optional.arm64)" = 1 ] || fail "当前发行包仅支持 Apple Silicon"
umask 022
INSTALL_ROOT='/Library/Application Support/IDV-LOGIN'
# Protect the parent directories too: owning only the app's files is not enough.
for DIRECTORY in /Library '/Library/Application Support' "$INSTALL_ROOT"; do
    [ ! -L "$DIRECTORY" ] || fail "安装目录不能是符号链接：$DIRECTORY"
    [ -e "$DIRECTORY" ] || mkdir -m 755 "$DIRECTORY"
    [ -d "$DIRECTORY" ] && [ "$(stat -f '%u' "$DIRECTORY")" = 0 ] || fail "安装目录必须属于 root：$DIRECTORY"
    MODE=$(stat -f '%Lp' "$DIRECTORY")
    [ "$((8#$MODE & 0022))" -eq 0 ] || fail "安装目录不能由普通用户修改：$DIRECTORY"
    [ -z "$(ls -lde "$DIRECTORY" | sed -n '2,$p')" ] || fail "安装目录存在额外 ACL，请先核对：$DIRECTORY"
done
STAGE=$(mktemp -d "$INSTALL_ROOT/.install-XXXXXX")
MANIFEST="$STAGE/trusted-manifest.json"
printf '%s' "$BUNDLED_MANIFEST_B64" | /usr/bin/base64 -D > "$MANIFEST"
[ "$(field schema_version)" = 2 ] || fail "不支持此校验清单版本"
ARCHIVE="${1:-}"
if [ -z "$ARCHIVE" ]; then
    printf '请将下载的 IDV-LOGIN 工具代码 ZIP 拖入窗口，然后回车：\n> '
    IFS= read -r ARCHIVE
    # Decode Terminal's drag escaping without evaluating any shell code.
    ARCHIVE=$(printf '%s' "$ARCHIVE" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')
    case "$ARCHIVE" in
        \"*\"|\'*\') ARCHIVE="${ARCHIVE:1:${#ARCHIVE}-2}" ;;
        *) ARCHIVE=$(printf '%s' "$ARCHIVE" | sed 's/\\\(.\)/\1/g') ;;
    esac
fi
[ -f "$ARCHIVE" ] || fail "请选择工具代码 ZIP 文件"
# Verify the private copy that will actually be unpacked, not a mutable user file.
cp "$ARCHIVE" "$STAGE/code.zip"
ARCHIVE="$STAGE/code.zip"
printf '正在校验工具代码 ZIP…\n'
ACTUAL=$(sha256 "$ARCHIVE")
INDEX=0
while EXPECTED=$(field "bundles.$INDEX.sha256" 2>/dev/null); do
    [ "$EXPECTED" != "$ACTUAL" ] || break
    INDEX=$((INDEX + 1))
done
[ "${EXPECTED:-}" = "$ACTUAL" ] || fail "ZIP 与此安装器的校验清单不匹配，请下载同一发行版的 SH 和 ZIP"
ENTRY="bundles.$INDEX"
MIN_MACOS=$(field "$ENTRY.min_macos")
CURRENT_MACOS=$(/usr/bin/sw_vers -productVersion | cut -d. -f1)
[ "$CURRENT_MACOS" -ge "$MIN_MACOS" ] || fail "此 Wine 运行时要求 macOS $MIN_MACOS 或更高版本"
WINE_COMPONENT=wine
if [ "$CURRENT_MACOS" -lt "$(field "$ENTRY.components.wine.min_macos")" ]; then
    WINE_COMPONENT=wine_x86_64
fi
WINE_ENTRY="$ENTRY.components.$WINE_COMPONENT"
[ "$CURRENT_MACOS" -ge "$(field "$WINE_ENTRY.min_macos")" ] || fail "没有适用于当前 macOS 的 Wine 运行时"
printf '已为 macOS %s 选择 %s Wine。\n' "$CURRENT_MACOS" "$(field "$WINE_ENTRY.variant")"
if [ "$(field "$WINE_ENTRY.variant")" = x86_64 ]; then
    if ! /usr/bin/arch -x86_64 /usr/bin/true 2>/dev/null; then
        printf '需要 Apple Rosetta 2，请按系统提示阅读并确认安装条款。\n'
        /usr/sbin/softwareupdate --install-rosetta || fail "Rosetta 2 未安装，已停止"
        /usr/bin/arch -x86_64 /usr/bin/true 2>/dev/null || fail "Rosetta 2 暂不可用，请重试安装"
    fi
fi
REQUIRED=$(field "$ENTRY.installation_space_bytes")
CACHE="$INSTALL_ROOT/download-cache"
[ ! -L "$CACHE" ] || fail "下载缓存目录不能是符号链接"
mkdir -p "$CACHE"
[ "$(stat -f '%u' "$CACHE")" = 0 ] || fail "下载缓存必须属于 root"
chmod -N "$CACHE"
chmod 700 "$CACHE"
# Cached archives already occupy disk; they are reused, not downloaded twice.
CACHED=0
for COMPONENT in python deps "$WINE_COMPONENT"; do
    COMPONENT_SHA=$(field "$ENTRY.components.$COMPONENT.sha256")
    COMPONENT_SIZE=$(field "$ENTRY.components.$COMPONENT.size")
    COMPONENT_CACHED=0
    for CANDIDATE in "$CACHE/$COMPONENT_SHA" "$CACHE/$COMPONENT_SHA.partial"; do
        if [ -f "$CANDIDATE" ] && [ ! -L "$CANDIDATE" ]; then
            BYTES=$(/usr/bin/stat -f '%z' "$CANDIDATE")
            [ "$BYTES" -le "$COMPONENT_SIZE" ] || BYTES="$COMPONENT_SIZE"
            COMPONENT_CACHED=$BYTES
            break
        fi
    done
    if [ ! -L "$CACHE/$COMPONENT_SHA.parts" ]; then
        for CHUNK in "$CACHE/$COMPONENT_SHA.parts/"*; do
            if [ -f "$CHUNK" ] && [ ! -L "$CHUNK" ]; then
                COMPONENT_CACHED=$((COMPONENT_CACHED + $(/usr/bin/stat -f '%z' "$CHUNK")))
            fi
        done
    fi
    [ "$COMPONENT_CACHED" -le "$COMPONENT_SIZE" ] || COMPONENT_CACHED=$COMPONENT_SIZE
    CACHED=$((CACHED + COMPONENT_CACHED))
done
REQUIRED=$((REQUIRED - CACHED))
AVAILABLE=$(df -Pk "$STAGE" | awk 'END {print $4}')
[ "$AVAILABLE" -ge "$((REQUIRED / 1024 + 1))" ] || fail "安装临时空间不足，需要约 $((REQUIRED / 1073741824 + 1)) GB 可用空间"
printf '工具代码 ZIP 校验通过，正在解包…\n'
/usr/bin/ditto -x -k "$ARCHIVE" "$STAGE/unpacked"
APP="$STAGE/unpacked/idv-login"
[ -f "$APP/bootstrap.py" ] && [ -f "$APP/launch.command" ] || fail "工具代码包不完整"
[ -f "$APP/cdn_download.py" ] || fail "代码包缺少依赖下载器"
mkdir -p "$CACHE"
chmod 700 "$CACHE"
# Bootstrap only the small Python PKG using system tools. All other components
# use the verified private interpreter and the hash-pinned code ZIP's downloader.
PYTHON_SHA=$(field "$ENTRY.components.python.sha256")
PYTHON_PKG="$CACHE/$PYTHON_SHA"
if [ ! -f "$PYTHON_PKG" ] || [ "$(sha256 "$PYTHON_PKG")" != "$PYTHON_SHA" ]; then
    PARTS="$CACHE/$PYTHON_SHA.parts"
    [ ! -L "$PARTS" ] && [ ! -L "$PYTHON_PKG" ] && [ ! -L "$PYTHON_PKG.assembling" ] || fail "无效的下载缓存"
    mkdir -p "$PARTS"
    PART_INDEX=0
    PENDING=0
    DOWNLOADS=(/usr/bin/curl --disable --parallel --parallel-max 4 --parallel-immediate)
    while PART_SHA=$(field "$ENTRY.components.python.chunks.$PART_INDEX.sha256" 2>/dev/null); do
        PART="$PARTS/$PART_INDEX"
        PART_SIZE=$(field "$ENTRY.components.python.chunks.$PART_INDEX.size")
        [ ! -L "$PART" ] && [ ! -L "$PART.tmp" ] || fail "无效的分块缓存"
        if [ ! -f "$PART" ] || [ "$(sha256 "$PART")" != "$PART_SHA" ]; then
            PART_URL=$(field "$ENTRY.components.python.chunks.$PART_INDEX.url")
            [ "$PENDING" -eq 0 ] || DOWNLOADS+=(--next)
            DOWNLOADS+=(--fail --location --globoff --show-error --proto '=https' --proto-redir '=https'
                --tlsv1.2 --retry 3 --connect-timeout 20 --max-time 600 --max-filesize "$PART_SIZE"
                --output "$PART.tmp" --url "$PART_URL")
            [ -t 2 ] || DOWNLOADS+=(--no-progress-meter)
            PENDING=$((PENDING + 1))
        fi
        PART_INDEX=$((PART_INDEX + 1))
    done
    [ "$PART_INDEX" -gt 0 ] || fail "Python 下载清单为空"
    if [ "$PENDING" -gt 0 ]; then
        printf 'Python：并行下载 %s 个分块（最多 4 路）…\n' "$PENDING"
        "${DOWNLOADS[@]}" || true
    fi
    FAILED=0
    for ((N=0; N<PART_INDEX; N++)); do
        PART="$PARTS/$N"
        PART_SHA=$(field "$ENTRY.components.python.chunks.$N.sha256")
        if [ -f "$PART.tmp" ] && [ "$(sha256 "$PART.tmp")" = "$PART_SHA" ]; then
            mv "$PART.tmp" "$PART"
        fi
        if [ ! -f "$PART" ] || [ "$(sha256 "$PART")" != "$PART_SHA" ]; then
            FAILED=$((FAILED + 1))
            rm -f -- "$PART.tmp"
        fi
    done
    [ "$FAILED" -eq 0 ] || fail "Python 有 $FAILED 个分块下载或校验失败；已保留通过校验的分块，请重试"
    : > "$PYTHON_PKG.assembling"
    for ((N=0; N<PART_INDEX; N++)); do cat "$PARTS/$N" >> "$PYTHON_PKG.assembling"; done
    verify_file "$PYTHON_PKG.assembling" "$PYTHON_SHA"
    mv "$PYTHON_PKG.assembling" "$PYTHON_PKG"
    rm -rf -- "$PARTS"
fi
printf '正在验证并展开 Python…\n'
/usr/sbin/pkgutil --check-signature "$PYTHON_PKG" >/dev/null
/usr/sbin/pkgutil --expand-full "$PYTHON_PKG" "$STAGE/python-expanded"
FRAMEWORK=$(find "$STAGE/python-expanded" -type d -name Python3.framework -prune)
[ -d "$FRAMEWORK" ] || fail "Python PKG 布局不符合预期"
mkdir -p "$APP/runtime/Wine"
mv "$FRAMEWORK" "$APP/runtime/Python3.framework"
/usr/bin/codesign --verify --deep --strict "$APP/runtime/Python3.framework"
/usr/sbin/spctl --assess --type execute "$APP/runtime/Python3.framework/Versions/Current/Resources/Python.app"
rm -rf -- "$STAGE/python-expanded"
PYTHON="$APP/runtime/Python3.framework/Versions/Current/bin/python3"
download_component() {
    "$PYTHON" -I -B "$APP/cdn_download.py" --manifest "$MANIFEST" --index "$INDEX" --component "$1" --cache "$CACHE"
}
printf '正在下载 Python 依赖…\n'
DEPS_ZIP=$(download_component deps)
/usr/bin/ditto -x -k "$DEPS_ZIP" "$APP"
[ -d "$APP/deps/PyQt6" ] || fail "Python 依赖包不完整"
printf '正在下载 Wine…\n'
WINE_ZIP=$(download_component "$WINE_COMPONENT")
/usr/bin/ditto -x -k "$WINE_ZIP" "$APP/runtime/Wine"
WINE_APP="$APP/runtime/Wine/$(field "$WINE_ENTRY.app_name")"
/usr/bin/codesign --verify --deep --strict "$WINE_APP"
/usr/sbin/spctl --assess --type execute "$WINE_APP"
chmod 755 "$APP/launch.command"
chown -R -P root:wheel "$APP"
chmod -RN "$APP"
chmod -R go-w "$APP"
DESTINATION="$INSTALL_ROOT/app"
BACKUP=""
[ ! -L "$DESTINATION" ] || fail "安装位置不能是符号链接"
if [ -e "$DESTINATION" ]; then
    [ -f "$DESTINATION/bootstrap.py" ] && [ -d "$DESTINATION/runtime/Python3.framework" ] || fail "安装位置被其他文件占用"
    BACKUP="${DESTINATION}.previous-$(date +%Y%m%d-%H%M%S)"
    [ ! -e "$BACKUP" ] || fail "已有同名备份，请稍后重试"
    mv "$DESTINATION" "$BACKUP"
fi
if ! mv "$APP" "$DESTINATION"; then
    [ -z "$BACKUP" ] || mv "$BACKUP" "$DESTINATION"
    fail "安装目录移动失败，已尝试恢复上一版本"
fi
# Shortcut creation and Finder integration do not need root permissions.
/usr/bin/sudo -H -u "#$SUDO_UID" -- "$DESTINATION/launch.command" --create-shortcut
rm -f -- "$PYTHON_PKG" "$DEPS_ZIP" "$WINE_ZIP"

# Optional permission for this user's normal launcher and game shortcuts only.
SUDO_RULE="/private/etc/sudoers.d/idv-login-launch-$SUDO_UID"
if [ -f "$SUDO_RULE" ]; then
    printf '已保留现有的工具启动免密授权。\n'
else
    printf '以后启动工具和游戏快捷方式时免输管理员密码？[y/N] '
    if IFS= read -r ANSWER && [[ "$ANSWER" = y || "$ANSWER" = Y ]]; then
        # Regex arguments require sudo >= 1.9.10. visudo rejects unsupported syntax.
        # Never grant a Python interpreter, a shell, or the internal --download entry.
        printf '#%s ALL=(root) NOPASSWD: NOSETENV: %s %s\n' "$SUDO_UID" \
            '/Library/Application\ Support/IDV-LOGIN/app/launch.command' \
            '^--(open-ui|uri idvlogin://start[?]game_id=[-A-Za-z0-9._~%+]+(&installation_id=[-A-Za-z0-9._~%+]+)?)$' \
            > "$STAGE/sudoers"
        if /usr/sbin/visudo -c -q -f "$STAGE/sudoers" && /usr/sbin/visudo -c -q; then
            /usr/bin/install -o root -g wheel -m 440 "$STAGE/sudoers" "$SUDO_RULE"
            if LC_ALL=C /usr/sbin/visudo -c 2>&1 | grep -F "/idv-login-launch-$SUDO_UID: parsed OK" >/dev/null; then
                printf '已启用当前用户的工具启动免密授权。\n'
            else
                rm -f -- "$SUDO_RULE"
                printf '系统未加载此规则，已撤销；仍使用普通密码授权启动。\n' >&2
            fi
        else
            printf 'sudo 规则检查未通过，仍使用普通密码授权启动。\n' >&2
        fi
    fi
fi
printf '安装完成：%s\n双击桌面 IDV-LOGIN.command 启动。\n' "$DESTINATION"
[ -z "$BACKUP" ] || printf '上一版本保留在：%s\n' "$BACKUP"
