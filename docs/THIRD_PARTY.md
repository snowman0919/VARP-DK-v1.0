# Third-party dependencies

## DRAMsim3

- Upstream: <https://github.com/umd-memsys/DRAMsim3>
- Commit: `29817593b3389f1337235d63cac515024ab8fd6e`
- License: MIT
- License SHA-256:
  `afe41cc4cd7926ab3ca4ef0aae9171a65ad60d0c14539ea7a3ce6df9bb024b89`

The checkout is created under ignored `build/deps/` by `make bootstrap`; it is
not vendored into this repository. The bundled DDR3 configuration is a
DRAMsim3 reference timing model, not proof of any vendor module, PCB, or
physical-memory timing.
