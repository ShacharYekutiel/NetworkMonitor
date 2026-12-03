// [infra-S1] S1-Q0 — the part of govc that saves a vcsim model (`object.save`), built from the same govmomi
// source tree as vcsim (fetch.sh --savemodel). govc itself is a nested module without a tag, so this two-import
// main is the smallest pinned way to get `object.save`. Used only by models/regen.sh.
package main

import (
	"os"

	"github.com/vmware/govmomi/cli"
	_ "github.com/vmware/govmomi/cli/about"
	_ "github.com/vmware/govmomi/cli/object"
)

func main() { os.Exit(cli.Run(os.Args[1:])) }
