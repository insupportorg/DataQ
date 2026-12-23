#!/bin/sh

# acap-build leaves the version suffix (e.g. "-ins") out of the .eap file name.
# Name the file after the manifest.json it was built from: DataQ_3_5_0-ins_aarch64.eap
move_eap() {
	name=$(sed -n 's/.*"appName" *: *"\([^"]*\)".*/\1/p' build/manifest.json)
	version=$(sed -n 's/.*"version" *: *"\([^"]*\)".*/\1/p' build/manifest.json | tr . _)
	mv build/*.eap "./${name}_${version}_$1.eap"
}

docker build --progress=plain --no-cache --build-arg ARCH=aarch64 --tag dataq .
docker cp $(docker create dataq):/opt/app ./build
move_eap aarch64
rm -rf build
docker build   --progress=plain --no-cache --tag acap .
docker cp $(docker create acap):/opt/app ./build
move_eap armv7hf
rm -rf build
