# firmware/contracts

Only the firmware's own contract check lives here (`tests/`). The contract
itself, its generator and the cross-language check are in `../../contracts/`.
The firmware builds from copies of the generated files that
`contracts/tools/contractgen` writes:

- `runtime/micropython/contract.py`
- `runtime/espidf/components/dusty_contract/include/dusty_contract.h`
