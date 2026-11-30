package main

import (
	"context"
	"flag"
	"fmt"
	"log"
	"os"
	"strings"

	ompweb "github.com/sondertara/xc-compatible-builds/apps/ompweb"
	sidecar "github.com/sondertara/xc-compatible-builds/shared/mygo-sidecar"
)

var version = "dev"

func formattedVersion() string {
	v := strings.TrimSpace(version)
	if v == "" || v == "dev" {
		return "dev"
	}
	if strings.HasPrefix(v, "v") {
		return v
	}
	return "v" + v
}

func main() {
	for _, arg := range os.Args[1:] {
		if arg == "--version" || arg == "-version" {
			fmt.Printf("ompweb-desktop %s\n", formattedVersion())
			return
		}
	}

	backendFlag := flag.String("backend", "", "path to ompweb executable")
	ompBinFlag := flag.String("omp-bin", "", "path to ompweb-omp executable (OMP_WEB_OMP_BIN)")
	packageDirFlag := flag.String("package-dir", "", "path to ompweb static root (OMP_WEB_PACKAGE_DIR)")
	portFlag := flag.Int("port", 0, "loopback listen port (default: ephemeral free port)")
	enableGPUFlag := flag.Bool("enable-gpu", false, "enable WebKitGTK GPU compositing")
	devToolsFlag := flag.Bool("devtools", false, "enable WebKitGTK Web Inspector")
	smokeTestFlag := flag.Bool("smoke-test", false, "run headless sidecar startup/auth smoke test and exit")
	uiSmokeFlag := flag.String("ui-smoke", "", "run real WebKitGTK window smoke test and write screenshot.png + ui-smoke-report.json to directory")
	versionFlag := flag.Bool("version", false, "print version and exit")
	flag.Parse()

	if *versionFlag {
		fmt.Printf("ompweb-desktop %s\n", formattedVersion())
		return
	}

	adapter := ompweb.NewAdapter(ompweb.Options{
		BackendPath: *backendFlag,
		OmpBinPath:  *ompBinFlag,
		PackageDir:  *packageDirFlag,
	})

	err := sidecar.Run(context.Background(), adapter, sidecar.Options{
		Port:           *portFlag,
		EnableGPU:      *enableGPUFlag,
		DevTools:       *devToolsFlag,
		SmokeTest:      *smokeTestFlag,
		UISmokeDir:     *uiSmokeFlag,
		ExtraPreloadJS: ompweb.ExtraPreloadJS,
	})
	if err != nil {
		log.Fatalf("ompweb-desktop: %v", err)
	}
}
