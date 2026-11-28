# NixOS module for dartctl / dartgui - HyperX Pulsefire Dart control.
#
# One package ships both front ends (dartctl.py dispatches on its first
# argument) plus the udev rules needed to reach the mouse without root.
#
# The mouse exposes three HID collections; only the vendor collection
# (usage page 0xFF00) speaks the NGENUITY protocol, and logind does not treat
# it as an input device, so TAG+="uaccess" alone is not enough. The explicit
# GROUP/MODE below is what grants access.
#
# Usage:
#   imports = [ ./dartctl ];
#   programs.dartctl.enable = true;
{ config, lib, pkgs, ... }:

let
  cfg = config.programs.dartctl;
in
{
  options.programs.dartctl = {
    enable = lib.mkEnableOption
      "dartctl/dartgui, userspace control for the HyperX Pulsefire Dart";

    group = lib.mkOption {
      type = lib.types.str;
      default = "users";
      description = ''
        Group granted read/write access to the mouse's hidraw nodes. Must be a
        group the desktop user belongs to.
      '';
    };
  };

  config = lib.mkIf cfg.enable {
    # Installs dartctl, dartgui, the desktop entry and the icon.
    environment.systemPackages = [ (pkgs.callPackage ./package.nix { }) ];

    services.udev.extraRules = ''
      # HyperX Pulsefire Dart - wireless dongle (03f0:068e / 0951:16e1)
      # and wired connection (03f0:088e / 0951:16e2)
      SUBSYSTEM=="hidraw", ATTRS{idVendor}=="03f0", ATTRS{idProduct}=="068e", GROUP="${cfg.group}", MODE="0660", TAG+="uaccess"
      SUBSYSTEM=="hidraw", ATTRS{idVendor}=="03f0", ATTRS{idProduct}=="088e", GROUP="${cfg.group}", MODE="0660", TAG+="uaccess"
      SUBSYSTEM=="hidraw", ATTRS{idVendor}=="0951", ATTRS{idProduct}=="16e1", GROUP="${cfg.group}", MODE="0660", TAG+="uaccess"
      SUBSYSTEM=="hidraw", ATTRS{idVendor}=="0951", ATTRS{idProduct}=="16e2", GROUP="${cfg.group}", MODE="0660", TAG+="uaccess"
    '';
  };
}
