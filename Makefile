PROJ_DIR := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))
EXT_NAME := dejaduck
EXT_CONFIG := $(PROJ_DIR)extension_config.cmake

# DuckDB's community workflow checks out the matching tools before configuration.
include extension-ci-tools/makefiles/duckdb_extension.Makefile
