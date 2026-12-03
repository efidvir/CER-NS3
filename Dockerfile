# Image of the simulator and its dashboard.  docker compose build   (README section 8)
#   BASE_IMAGE   an Ubuntu 24.04 image; set it to an internal registry's copy when Docker Hub is not reachable
#   LIVE_TRACE   1: the simulator can write the live trace of the dashboard (patches/live_trace.patch, same results);
#                0: the simulator source exactly as it is, the live view then shows only the simulated hours
#   DEBUG_BUILD  1: a second ns-3 build that can write NS_LOG messages (option "ns-3 log" of an experiment); 0: without it
#   REPORT_PATCH 1: the report tools name the analysis window instead of "6-h window" (patches/report_window.patch, wording
#                only); 0: the files as they are in context/code
#   JOBS         parallel compile jobs; empty = all processors
#   context/magneton/  the Magneton method, laid over context/code; may be empty (README section 6)
#   certs/       optional *.crt files of the company certificate authority (needed behind a TLS-inspecting proxy)
#   third_party/ns-3.45-source.tar.bz2  the ns-3.45 source tree (README.md section 8)
ARG BASE_IMAGE=ubuntu:24.04

FROM ${BASE_IMAGE} AS build
ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends g++ cmake ninja-build python3 bzip2 ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src
COPY third_party/ third_party/
# checksum of the source archive
ARG NS3_SHA256=699ee5d75a082a89acab75048edc7b1ff35d5c4f2cc52e36b4ee74e5c1ce3127
RUN echo "$NS3_SHA256  third_party/ns-3.45-source.tar.bz2" | sha256sum -c && mkdir ns-3.45 && tar xjf third_party/ns-3.45-source.tar.bz2 -C ns-3.45 --strip-components=1 \
    && rm -rf ns-3.45/scratch/subdir ns-3.45/scratch/nested-subdir && test "$(cat ns-3.45/VERSION)" = 3.45
RUN apt-get update && apt-get install -y --no-install-recommends patch && rm -rf /var/lib/apt/lists/*
WORKDIR /src/ns-3.45
ARG JOBS=
# only the modules the simulator includes
ARG MODULES=core,network,internet,point-to-point,applications,traffic-control
# ns-3 itself first: another simulator source or another patch then compiles one file only.  The two libraries pull in
# the others.  `optimized` adds -march=native by default, switched off (the profile is then called release and the file
# has no -optimized suffix) so that the image also runs on another CPU
RUN ./ns3 configure --build-profile=optimized --disable-examples --disable-tests --enable-modules=$MODULES \
        -- -DNS3_NATIVE_OPTIMIZATIONS=OFF \
    && ./ns3 build ${JOBS:+-j $JOBS} applications point-to-point
# a second ns-3 with NS_LOG and asserts (profile default), in a folder of its own
ARG DEBUG_BUILD=1
RUN [ "$DEBUG_BUILD" != 1 ] || { cp -r /src/ns-3.45 /src/ns-3.45-debug && cd /src/ns-3.45-debug \
    && rm -rf build cmake-cache .lock-ns3_linux_build \
    && ./ns3 configure --build-profile=default --disable-examples --disable-tests --enable-modules=$MODULES \
    && ./ns3 build ${JOBS:+-j $JOBS} applications point-to-point; }
COPY context/code/unified_sim/cc/mw-unified.cc scratch/mw-unified.cc
COPY patches/ /src/patches/
ARG LIVE_TRACE=1
# --fuzz=0: a source that differs at the places of the patch stops the build instead of being changed at the wrong line
RUN [ "$LIVE_TRACE" != 1 ] || patch --no-backup-if-mismatch --fuzz=0 scratch/mw-unified.cc /src/patches/live_trace.patch || { \
        echo "patches/live_trace.patch does not fit this mw-unified.cc.  Build without the live trace" \
             "(docker compose build --build-arg LIVE_TRACE=0) or adapt the patch to this source."; exit 1; }
RUN { ./ns3 build mw-unified || { [ "$LIVE_TRACE" != 1 ] || echo "If the error is in LiveTrace, this simulator source is too" \
        "different from v8 for patches/live_trace.patch: build with --build-arg LIVE_TRACE=0 or adapt the patch."; exit 1; }; } \
    && mkdir -p /out/ns3/build/lib /out/bin \
    && cp build/lib/*.so* /out/ns3/build/lib/ \
    && cp build/scratch/ns3.45-mw-unified /out/bin/mw-unified \
    && cp LICENSE AUTHORS /out/ns3/
# the same simulator source with the second ns-3; used only when an experiment asks for the ns-3 log
RUN [ "$DEBUG_BUILD" != 1 ] || { cp scratch/mw-unified.cc /src/ns-3.45-debug/scratch/ && cd /src/ns-3.45-debug \
    && ./ns3 build mw-unified \
    && mkdir -p /out/ns3-debug/build/lib \
    && cp build/lib/*.so* /out/ns3-debug/build/lib/ \
    && cp build/scratch/ns3.45-mw-unified-default /out/bin/mw-unified-debug \
    && strip --strip-unneeded /out/bin/mw-unified-debug /out/ns3-debug/build/lib/*.so*; }
# image_info.json: what this image can do, found out by running it on a network of two sites.  ns-3 prints all its log
# components when NS_LOG names an unknown one.  NS_LOG=print-list shows only those registered before log.cc: these do not
# understand level names in NS_LOG (=level_info prints nothing), only =** or =all, hence log_all_only
RUN cd /tmp && echo '{"devices":[{"id":1},{"id":2}],"links":[{"a":1,"b":2}]}' > two.json && touch live components early \
    && MWU_LIVE_TRACE=/tmp/live LD_LIBRARY_PATH=/out/ns3/build/lib \
       /out/bin/mw-unified --topo=two.json --simHours=0.25 --outDir=/tmp/two \
    && { [ ! -x /out/bin/mw-unified-debug ] || ( ulimit -c 0; export LD_LIBRARY_PATH=/out/ns3-debug/build/lib; \
       NS_LOG=print-list /out/bin/mw-unified-debug > early; NS_LOG=all-components \
       /out/bin/mw-unified-debug --topo=two.json --simHours=0.25 --outDir=/tmp/two > components 2> /dev/null; true ); } \
    && python3 -c 'import hashlib, json, os, re; \
src = "/src/ns-3.45/"; trace = "\"k\":\"end\"" in open("live").read(); debug = os.path.exists("/out/bin/mw-unified-debug"); \
names, early = [[x.split("=")[0] for x in open(f) if "=" in x] for f in ("components", "early")]; \
assert trace == (os.environ["LIVE_TRACE"] == "1"), "the simulator wrote no live trace"; \
assert debug == bool(names), "the debug build did not print its log components"; \
json.dump({"trace": trace, "debug_binary": debug, "ns3": open(src + "VERSION").read().strip(), \
           "profile": re.search(r"BUILD_PROFILE = .(\w+)", open(src + ".lock-ns3_linux_build").read())[1], \
           "binary_md5": hashlib.md5(open("/out/bin/mw-unified", "rb").read()).hexdigest(), "log_components": names, "log_all_only": early}, open("/out/image_info.json", "w"), indent=1)'

# the report tools of the copied code with patches/report_window.patch; context/ and the repository stay as they are
COPY context/code/unified_sim/report/ /out-code/unified_sim/report/
ARG REPORT_PATCH=1
RUN [ "$REPORT_PATCH" != 1 ] || patch -d /out-code -p1 --no-backup-if-mismatch --fuzz=0 < /src/patches/report_window.patch || { \
        echo "patches/report_window.patch does not fit the report tools.  When they name the window by" \
             "themselves, build with --build-arg REPORT_PATCH=0, else adapt the patch."; exit 1; }

FROM ${BASE_IMAGE}
ARG DEBIAN_FRONTEND=noninteractive
COPY certs/ /usr/local/share/ca-certificates/
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates python3 python3-venv libstdc++6 \
        procps coreutils \
    && update-ca-certificates && rm -rf /var/lib/apt/lists/* \
    && python3 -m venv /opt/mwu/venv
COPY requirements.txt /opt/mwu/requirements.txt
RUN PIP_CERT=/etc/ssl/certs/ca-certificates.crt /opt/mwu/venv/bin/pip install --no-cache-dir -r /opt/mwu/requirements.txt
COPY --from=build /out/ /opt/mwu/
COPY context/code/ /opt/mwu/code/
# the algorithm: an empty folder gives an image without Magneton (README section 6)
COPY context/magneton/ /opt/mwu/code/
COPY --from=build /out-code/ /opt/mwu/code/
# the guides of the dashboard, shown by its page Help
COPY README.md DESIGN.md /opt/mwu/docs/
# what was changed in the simulator source before it was compiled (/opt/mwu/code holds the unchanged one) and in the reports
COPY patches/ /opt/mwu/patches/
COPY app/ /opt/mwu/app/
# the dashboard user owns the sets folder only, where attached topology sets are linked at start
RUN useradd -m -u 1000 sim 2>/dev/null || true; mkdir -p /data /topologies \
    && chown 1000 /data /opt/mwu/code/unified_sim/topology/sets && chmod u+w /opt/mwu/code/unified_sim/topology/sets
ENV MWU_CODE=/opt/mwu/code MWU_DATA=/data MWU_BINARY=/opt/mwu/bin/mw-unified MWU_NS3_DIR=/opt/mwu/ns3 \
    MWU_BINARY_DEBUG=/opt/mwu/bin/mw-unified-debug MWU_NS3_DEBUG_DIR=/opt/mwu/ns3-debug \
    MWU_EXTRA_SETS=/topologies MPLBACKEND=Agg PYTHONDONTWRITEBYTECODE=1 \
    PATH=/opt/mwu/venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
USER 1000
VOLUME /data
EXPOSE 8080
CMD ["python", "/opt/mwu/app/server.py"]
