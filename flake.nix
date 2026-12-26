{
  description = "Independent Listener contract and Matrix store scenarios";
  # flake.lock holds build-base at fa14a93, which has the native inputs of listener-recording.
  inputs.base.url = "github:LiGoldragon/build-base";
  outputs = { self, base }: base.lib.workspaceOutputs {
    cargoNix = ./Cargo.nix;
    memberChecks = { check, ... }: { listener-tests = check "listener-tests" [ "datom" ]; };
    extraChecks = { pkgs, toolchain, check, ... }: {
      plain = check "listener-tests" [];
      fmt = pkgs.runCommand "listener-tests-format" { nativeBuildInputs = [ toolchain ]; } ''
        rustfmt --edition 2024 --check ${./src}/lib.rs ${./tests}/memory.rs ${./tests}/contracts.rs ${./tests}/kernel_refusals.rs ${./tests}/support/mod.rs ${./examples}/*.rs
        touch $out
      '';
    };
  };
}
