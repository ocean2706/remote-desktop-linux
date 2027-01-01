cmake_minimum_required(VERSION 3.16)
project(remmina-plugin-linuxrdp C)

set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)

find_package(PkgConfig REQUIRED)
pkg_check_modules(REMMINA REQUIRED remmina)
pkg_check_modules(GTK3 REQUIRED gtk+-3.0)
pkg_check_modules(ZLIB REQUIRED zlib)

add_library(remmina-plugin-linuxrdp SHARED
    src/linuxrdp_plugin.c
)

set_target_properties(remmina-plugin-linuxrdp PROPERTIES
    PREFIX ""
    OUTPUT_NAME "remmina-plugin-linuxrdp"
)

target_include_directories(remmina-plugin-linuxrdp PRIVATE
    ${REMMINA_INCLUDE_DIRS}
    ${GTK3_INCLUDE_DIRS}
    ${ZLIB_INCLUDE_DIRS}
)

target_link_libraries(remmina-plugin-linuxrdp PRIVATE
    ${REMMINA_LIBRARIES}
    ${GTK3_LIBRARIES}
    ${ZLIB_LIBRARIES}
    pthread
)

install(TARGETS remmina-plugin-linuxrdp
    LIBRARY DESTINATION ${REMMINA_PLUGINDIR}
)
