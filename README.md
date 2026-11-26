# 并行与分布式计算课程设计

完成了题目 1 的多线程归并排序和题目 2 的分布式矩阵乘法。

构建：

```sh
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release -DPJ_NATIVE=ON
cmake --build build -j 2
./build/merge_sort 1009 7 3 1
```

运行：

```sh
./build/matrix_multiply coordinator 127.0.0.1 39127 3 65 3 1
./build/matrix_multiply worker 127.0.0.1 39127
```

```sh
results_dir=$(mktemp -d)
python3 scripts/benchmark.py sort --cpus 24,25,26,27,28,29,30,31 \
  > "$results_dir/sort.csv"
docker build -t parallel-computing-pj:bench .
python3 scripts/benchmark.py docker --cpus 24,25,26,27,28,29,30,31 \
  --coordinator-cpu 23 > "$results_dir/docker.csv"
```

Ubuntu和Mac混合运算：

```sh
# 在 Mac 上执行
clang++ -std=c++20 -O3 -DNDEBUG -pthread -mcpu=native \
  src/matrix_multiply.cpp -o matrix_multiply

# 在能 SSH 到两台机器的环境中执行
python3 scripts/benchmark.py lan --ubuntu-host homelab-server --mac-host homelab-mac \
  --ubuntu-binary /path/on/ubuntu/build/matrix_multiply \
  --mac-binary /path/on/mac/matrix_multiply --coordinator-cpu 23 --ubuntu-cpu 24 \
  --bind 127.0.0.1 --ssh-tunnel-target ubuntu@192.168.1.105 > "$results_dir/lan.csv"
```

绘制结果：

```sh
python3 scripts/plot_results.py --results "$results_dir" --figures "$results_dir/figures"
```
