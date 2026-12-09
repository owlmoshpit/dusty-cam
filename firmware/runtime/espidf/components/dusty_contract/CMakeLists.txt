# Header-only: the generated wire constants, copied from contracts/gen/c by
# contracts/tools/contractgen. Its own component rather than part of
# dusty_core because both dusty_core and dusty_ble need it, and dusty_ble
# deliberately does not depend on dusty_core (ble_frame.c is host-testable
# standalone).
idf_component_register(INCLUDE_DIRS "include")
