#!/usr/bin/env bash
#############################################################################
# File    : run_nuclearizer.sh
# Author  : WingYeung Ma
# Version : 2026-12-14 - Initial version.
# Notes   : Runs Nuclearizer on one generated config, inside the
#           backend-pipeline image.
#           Usage: bash run_nuclearizer.sh <generated Nuclearizer config>
#############################################################################

set -eo pipefail
source /etc/profile.d/megalib.sh

config_file="$1"
geometry_file=$(sed -n 's:.*<GeometryFileName>\(.*\)</GeometryFileName>.*:\1:p' "$config_file")
geometry_dir=$(dirname "$geometry_file")

# Revan needs the absorption tables in ./absorptions
cd "$geometry_dir"

# Make the absorption tables with cosima if they are missing
if [ ! -d absorptions ]; then
    new_tables=$(mktemp -d "$geometry_dir/.absorptions-XXXXXX")
    printf 'Version 1\nGeometry %s\nPhysicsListEM Standard\nCreateCrossSectionFiles %s\n' \
        "$geometry_file" "$new_tables" > "$new_tables.source"
    (cd /tmp && cosima "$new_tables.source")
    ls "$new_tables"/Xsection.Total.*.rsp > /dev/null
    rm -f "$new_tables.source"
    
    # Keep the tables made by another run if it finished first
    mv -T "$new_tables" absorptions || rm -rf "$new_tables"
fi

exec nuclearizer -c "$config_file" -a
