.PHONY: build build-windows build-linux clean dist-clean run

# Application name
APP_NAME = mooshimeter

# Hidden imports needed for bleak on Windows
HIDDEN_IMPORTS_WINDOWS = --hidden-import=winrt.windows.foundation.collections \
                         --hidden-import=winrt.windows.foundation \
                         --hidden-import=winrt.windows.devices.bluetooth \
                         --hidden-import=winrt.windows.devices.bluetooth.advertisement \
                         --hidden-import=winrt.windows.devices.bluetooth.genericattributeprofile \
                         --hidden-import=winrt.windows.devices.enumeration \
                         --hidden-import=winrt.windows.storage.streams

# Auto-detect platform and build
build:
ifeq ($(OS),Windows_NT)
	@echo Building for Windows...
	pyinstaller --onefile --name $(APP_NAME) --console $(HIDDEN_IMPORTS_WINDOWS) main.py
else
	@echo Building for Linux...
	pyinstaller --onefile --name $(APP_NAME) --console main.py
endif

# Build specifically for Windows
build-windows:
	pyinstaller --onefile --name $(APP_NAME) --console $(HIDDEN_IMPORTS_WINDOWS) main.py

# Build specifically for Linux
build-linux:
	pyinstaller --onefile --name $(APP_NAME) --console main.py

# Build with directory (faster startup) - auto-detect platform
build-dir:
ifeq ($(OS),Windows_NT)
	pyinstaller --onedir --name $(APP_NAME) --console $(HIDDEN_IMPORTS_WINDOWS) main.py
else
	pyinstaller --onedir --name $(APP_NAME) --console main.py
endif

# Clean build artifacts
clean:
	rm -rf build dist __pycache__ *.spec

# Clean everything including dist
dist-clean: clean

# Run the built executable
run:
	.\dist\$(APP_NAME).exe
