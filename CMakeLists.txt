cmake_minimum_required(VERSION 3.5)
set(TARGET_NAME stacktakt_optimizer)
set(EXTENSION_NAME ${TARGET_NAME}_extension)
project(${TARGET_NAME})
set(CMAKE_CXX_STANDARD 17)
build_static_extension(${TARGET_NAME} src/stacktakt_optimizer.cpp)
build_loadable_extension(${TARGET_NAME} " " src/stacktakt_optimizer.cpp)
install(TARGETS ${EXTENSION_NAME} EXPORT "${DUCKDB_EXPORT_SET}"
        LIBRARY DESTINATION "${INSTALL_LIB_DIR}"
        ARCHIVE DESTINATION "${INSTALL_LIB_DIR}")
