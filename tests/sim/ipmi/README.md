# IPMI simulator for the stage E collector tests

`backend/tests/test_stage_e_ipmi.py` starts OpenIPMI's `ipmi_sim` (Debian/Ubuntu package
`openipmi`) with `sim.emu` (one BMC, a temperature and a fan sensor with full SDR records) and a
`lan.conf` written per run (a free UDP port, user `monitor` with a per-run password at privilege
level User). `ipmitool` (package `ipmitool`) talks to it over `lanplus`. Without either program
the tests skip with that reason.

The simulator supports cipher suites 0-3 only, so the tests use suite 3; suite 17 (the product's
default) is checked against the argument list only.
