{ lib
, python3Packages
, gtk4
, graphene
, pango
, gdk-pixbuf
, harfbuzz
, cairo
, glib
, gobject-introspection
, fontconfig
, freetype
, makeWrapper
}:

# Single-file build: the protocol layer, CLI, GTK4 GUI and translations all
# live in dartctl.py, which is generated from the modular sources next to it.
let
  # GTK needs its typelibs on GI_TYPELIB_PATH and its libraries on
  # LD_LIBRARY_PATH. pango and glib must be referenced through their "out"
  # output: the bare attribute resolves to "bin", which ships no typelibs and
  # produces "Typelib file for namespace 'PangoCairo' not found".
  typelibPath = lib.makeSearchPath "lib/girepository-1.0" [
    gtk4 graphene pango.out gdk-pixbuf glib.out gobject-introspection
    harfbuzz fontconfig freetype
  ];
  libraryPath = lib.makeLibraryPath [
    gtk4 graphene pango gdk-pixbuf harfbuzz cairo glib fontconfig freetype
  ];
  pyPath = python3Packages.pygobject3;
in
python3Packages.buildPythonApplication {
  pname = "dartctl";
  version = "1.0.0";
  format = "other";

  src = ./.;

  nativeBuildInputs = [ makeWrapper ];

  # Only needed so the GUI half can import gi; the CLI half never does.
  propagatedBuildInputs = [ pyPath ];

  dontBuild = true;
  doCheck = false;

  installPhase = ''
    runHook preInstall

    install -Dm755 dartctl.py $out/bin/dartctl
    # `dartgui` is the same file; it dispatches on its first argument.
    # A wrapper (not a symlink) so the two entry points can differ.
    makeWrapper $out/bin/dartctl $out/bin/dartgui \
      --add-flags gui

    install -Dm644 README.md   $out/share/doc/dartctl/README.md
    install -Dm644 PROTOCOL.md $out/share/doc/dartctl/PROTOCOL.md
    install -Dm644 HANDOFF.md  $out/share/doc/dartctl/HANDOFF.md

    install -Dm644 dartgui.desktop \
      $out/share/applications/dartgui.desktop
    install -Dm644 icons/dartgui.svg \
      $out/share/icons/hicolor/scalable/apps/dartgui.svg

    substituteInPlace $out/share/applications/dartgui.desktop \
      --replace-fail "@DARTGUI@" "$out/bin/dartgui" \
      --replace-fail "@ICON@" "$out/share/icons/hicolor/scalable/apps/dartgui.svg"

    runHook postInstall
  '';

  postFixup = ''
    for exe in dartctl dartgui; do
      wrapProgram $out/bin/$exe \
        --prefix GI_TYPELIB_PATH : "${typelibPath}" \
        --prefix LD_LIBRARY_PATH : "${libraryPath}" \
        --set-default GDK_BACKEND "wayland,x11"
    done
  '';

  meta = with lib; {
    description = "Configure a HyperX Pulsefire Dart from Linux";
    longDescription = ''
      Userspace implementation of the HyperX NGENUITY HID protocol, providing
      LED control, DPI profiles, button remapping, polling rate and battery
      status for the Pulsefire Dart without the Windows-only vendor software.
      Ships a CLI and a GTK4 control panel in a single file.
    '';
    license = licenses.mit;
    platforms = platforms.linux;
    mainProgram = "dartctl";
  };
}
