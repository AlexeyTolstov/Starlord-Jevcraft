SearchJev + LoRA для Jevcraft на Windows x64
Проверено по коду AlexeyTolstov/Starlord-Jevcraft, коммит 3e79577.
Отдельный запуск с Triton Windows и Flash Linear Attention для Gated DeltaNet.

Поместите searchjev_gpu.py и trevor_gpu_cases.json рядом со Start.bat.
Остановите текущий сервер модели и выполняйте команды в PowerShell в корне проекта.
Нужны уже работающий SearchJev, его веса, адаптер SearchJev с alpha=32,
Python 3.11 x64, PyTorch 2.10.x с CUDA, Transformers 5.3.0 и NVIDIA Ampere или новее с BF16.

1. Проверка среды
.\.venv\Scripts\python.exe .\searchjev_gpu.py check

2. Установка дополнений и сравнение без Minecraft
.\.venv\Scripts\python.exe .\searchjev_gpu.py test

При первом запуске pip скачивает triton-windows, fla-core и einops, проверяет
SHA-256 пакетов и ставит их отдельно в %LOCALAPPDATA%\Jevcraft\searchjev-gpu.
Скрипт не устанавливает их в .venv. Компиляция при прогреве может занять несколько минут.
Два отдельных процесса загружают одну и ту же модель с LoRA. Обычный процесс должен
показать FLA Gated DeltaNet 0 / 18, ускоренный — 18 / 18. При этом общее предупреждение
fast path is not available возможно из-за отсутствия causal-conv1d.
Из журнала 2026-12-25T07-33-43.002Z-20372 взяты state и questions строк 35, 316, 318, 336.
После одного прогрева для каждого запроса измеряется медиана трёх вызовов predict
с синхронизацией GPU. Замер включает подготовку запроса без HTTP и очереди.
Сравниваются выбранные варианты и вероятности последнего повтора.
Отчёт хранится в %LOCALAPPDATA%\Jevcraft\searchjev-gpu\benchmark.json.
Если скорость не выросла или вывод содержит CHECK, изучите отчёт перед игрой.
Четыре примера не гарантируют одинаковые решения на других вопросах.

3. Необязательная проверка через штатный launch.py
.\.venv\Scripts\python.exe .\searchjev_gpu.py demo

4. Пример для мира trevor01 и порта 31415 из последнего рана
.\.venv\Scripts\python.exe .\searchjev_gpu.py start --goal full -n 100000 --mc-port 31415 --name Trevor --world-id trevor01

Порт должен совпадать с портом открытого мира. Для другого мира укажите другой --world-id.
Запускатель сам передаёт --adapter-path SearchJev --backend searchjev --device cuda.
После смены адаптера или serve.py повторите test. Обычный запуск остаётся доступен
через Start.bat с вашими прежними параметрами, включая --adapter-path SearchJev.
