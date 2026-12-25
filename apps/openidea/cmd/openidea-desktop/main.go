package main

import (
	"context"
	"flag"
	"fmt"
	"log"
	"os"
	"strings"

	openidea "github.com/sondertara/xc-compatible-builds/apps/openidea"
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
			fmt.Printf("openidea-desktop %s\n", formattedVersion())
			return
		}
	}

	backendFlag := flag.String("backend", "", "path to openidea-server executable")
	staticDirFlag := flag.String("static-dir", "", "frontend dist directory override (OPENIDEA_STATIC_DIR)")
	dataDirFlag := flag.String("data-dir", "", "OpenIDEA data directory override (OPENIDEA_DATA_DIR)")
	toolsDirFlag := flag.String("tools-dir", "", "bundled LSP tools directory override (OPENIDEA_TOOLS_DIR)")
	projectFlag := flag.String("project", "", "workspace directory to open on startup (OPENIDEA_PROJECT)")
	portFlag := flag.Int("port", 0, "loopback listen port (default: ephemeral free port)")
	enableGPUFlag := flag.Bool("enable-gpu", false, "enable WebKitGTK GPU compositing")
	devToolsFlag := flag.Bool("devtools", false, "enable WebKitGTK Web Inspector")
	smokeTestFlag := flag.Bool("smoke-test", false, "run headless sidecar startup/auth smoke test and exit")
	uiSmokeFlag := flag.String("ui-smoke", "", "run real WebKitGTK window smoke test and write screenshot.png + ui-smoke-report.json to directory")
	versionFlag := flag.Bool("version", false, "print version and exit")
	flag.Parse()

	if *versionFlag {
		fmt.Printf("openidea-desktop %s\n", formattedVersion())
		return
	}

	adapter := openidea.NewAdapter(openidea.Options{
		BackendPath: *backendFlag,
		StaticDir:   *staticDirFlag,
		DataDir:     *dataDirFlag,
		ToolsDir:    *toolsDirFlag,
		Project:     *projectFlag,
	})

	err := sidecar.Run(context.Background(), adapter, sidecar.Options{
		Port:       *portFlag,
		EnableGPU:  *enableGPUFlag,
		DevTools:   *devToolsFlag,
		SmokeTest:  *smokeTestFlag,
		UISmokeDir: *uiSmokeFlag,
	})
	if err != nil {
		log.Fatalf("openidea-desktop: %v", err)
	}
}
