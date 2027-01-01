Name:           mediagrab
Version:        0.1.64
Release:        1%{?dist}
Summary:        Native Linux download manager with browser media capture
License:        GPL-3.0-or-later
URL:            https://github.com/SakibShahariar/MediaGrab
Source0:        https://github.com/SakibShahariar/MediaGrab/archive/refs/tags/v%{version}.tar.gz
BuildArch:      noarch

BuildRequires:  pyproject-rpm-macros
BuildRequires:  python3-devel
BuildRequires:  python3dist(setuptools)
BuildRequires:  python3dist(pytest)
BuildRequires:  desktop-file-utils
BuildRequires:  appstream

Requires:       python3-gobject
Requires:       gtk4
Requires:       libadwaita
Recommends:     ffmpeg-free

%description
MediaGrab is a GTK4/libadwaita download manager for Linux. It supports direct
HTTP(S) downloads, browser media capture, and optional FFmpeg-backed HLS/DASH
stream downloads.

%prep
%autosetup -n MediaGrab-%{version}

%generate_buildrequires
%pyproject_buildrequires

%build
%pyproject_wheel

%install
%pyproject_install
%pyproject_save_files mediagrab

install -Dpm 0644 data/io.github.SakibShahariar.MediaGrab.desktop \
    %{buildroot}%{_datadir}/applications/io.github.SakibShahariar.MediaGrab.desktop
install -Dpm 0644 data/icons/hicolor/scalable/apps/io.github.SakibShahariar.MediaGrab.svg \
    %{buildroot}%{_datadir}/icons/hicolor/scalable/apps/io.github.SakibShahariar.MediaGrab.svg
install -Dpm 0644 data/icons/hicolor/scalable/apps/io.github.SakibShahariar.MediaGrab-mono.svg \
    %{buildroot}%{_datadir}/icons/hicolor/scalable/apps/io.github.SakibShahariar.MediaGrab-mono.svg
install -Dpm 0644 data/icons/hicolor/symbolic/apps/io.github.SakibShahariar.MediaGrab-symbolic.svg \
    %{buildroot}%{_datadir}/icons/hicolor/symbolic/apps/io.github.SakibShahariar.MediaGrab-symbolic.svg
install -Dpm 0644 data/io.github.SakibShahariar.MediaGrab.metainfo.xml \
    %{buildroot}%{_datadir}/metainfo/io.github.SakibShahariar.MediaGrab.metainfo.xml
install -Dpm 0644 scripts/install_native_host.py \
    %{buildroot}%{_datadir}/mediagrab/install_native_host.py
install -Dpm 0755 scripts/install_browser_integration.py \
    %{buildroot}%{_datadir}/mediagrab/install_browser_integration.py
install -d -m 0755 %{buildroot}%{_datadir}/mediagrab/browser-extension
cp -a browser-extension/firefox browser-extension/chromium \
    %{buildroot}%{_datadir}/mediagrab/browser-extension/

%check
desktop-file-validate data/io.github.SakibShahariar.MediaGrab.desktop
appstreamcli validate --no-net data/io.github.SakibShahariar.MediaGrab.metainfo.xml
PYTHONPATH=app python3 -m pytest -q

%files -f %{pyproject_files}
%{_bindir}/mediagrab
%{_bindir}/mediagrab-inspect
%{_bindir}/mediagrab-native-host
%{_bindir}/mediagrab-service
%license LICENSE
%doc README.md docs/fedora-packaging.md
%{_datadir}/applications/io.github.SakibShahariar.MediaGrab.desktop
%{_datadir}/icons/hicolor/scalable/apps/io.github.SakibShahariar.MediaGrab.svg
%{_datadir}/icons/hicolor/scalable/apps/io.github.SakibShahariar.MediaGrab-mono.svg
%{_datadir}/icons/hicolor/symbolic/apps/io.github.SakibShahariar.MediaGrab-symbolic.svg
%{_datadir}/metainfo/io.github.SakibShahariar.MediaGrab.metainfo.xml
%{_datadir}/mediagrab/install_native_host.py
%{_datadir}/mediagrab/install_browser_integration.py
%{_datadir}/mediagrab/browser-extension/firefox/
%{_datadir}/mediagrab/browser-extension/chromium/

%changelog
* Fri Jan 01 2027 MediaGrab contributors <noreply@github.com> - 0.1.64-1
- Reject unvalidated HLS segment lengths and prefer per-variant bandwidth fallback.
* Fri Jan 01 2027 MediaGrab contributors <noreply@github.com> - 0.1.54-1
- Preserve previously known expected size when a progress checkpoint omits it.
* Fri Jan 01 2027 MediaGrab contributors <noreply@github.com> - 0.1.49-1
- Persist guarded task lifecycle transitions from the GTK queue into the core task manager.
* Fri Jan 01 2027 MediaGrab contributors <noreply@github.com> - 0.1.48-1
- Correct the checkpoint path-preservation regression test.
* Thu Dec 31 2026 MediaGrab contributors <noreply@github.com> - 0.1.47-1
- Add a GTK-independent task-manager lifecycle API with guarded transitions and quiet progress checkpoints.
* Thu Dec 31 2026 MediaGrab contributors <noreply@github.com> - 0.1.46-1
- Correct task-ledger regression expectations and retain completed-state queue semantics.
* Thu Dec 31 2026 MediaGrab contributors <noreply@github.com> - 0.1.15-1
- Retain opaque browser media responses as video candidates and run background size discovery.
* Thu Dec 31 2026 MediaGrab contributors <noreply@github.com> - 0.1.8-1
- Use the latest merged candidate metadata when handing downloads to the desktop.
- Exclude transient size-probe promises from persisted browser metadata.
* Thu Dec 31 2026 MediaGrab contributors <noreply@github.com> - 0.1.4-1
- Harden estimated-size review metadata validation and add regression tests.
* Thu Dec 31 2026 MediaGrab contributors <noreply@github.com> - 0.1.4-1
- Preserve estimated video sizes through muxed-stream confirmation and skip redundant probes.
- Fix browser popup version badge layout.

* Thu Dec 31 2026 MediaGrab Maintainers - 0.1.2-1
- Forward estimated browser media sizes and expose component versions.
- Initial Fedora RPM packaging.
