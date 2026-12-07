FROM --platform=linux/amd64 {image}
ENV GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath GIT_CONFIG_VALUE_0=/dev/null
ENV PATH=/usr/local/bin:{runtime_root}/env/bin:$PATH
# The harness's launcher: resolve TVM from the worktree and its own build.
COPY --chmod=0755 <<'EOF' /usr/local/bin/python
#!/bin/sh
lib=/workspace/repo/build/lib; [ -d "$lib" ] || lib=/workspace/repo/build
export PYTHONPATH="/workspace/repo/python${{PYTHONPATH:+:$PYTHONPATH}}" TVM_LIBRARY_PATH="$lib"
export LD_LIBRARY_PATH="$lib${{LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}}"
exec {runtime_root}/env/bin/python "$@"
EOF
RUN cp -a {runtime_root}/seed /workspace/repo
WORKDIR /workspace/repo
RUN cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=RelWithDebInfo -DUSE_LLVM=llvm-config -DUSE_CUDA=OFF -DUSE_GTEST=OFF && cmake --build build --parallel "$(nproc)"
