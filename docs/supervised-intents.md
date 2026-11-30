# Treinamento e operação do classificador supervisionado

## Dataset e treinamento offline

O corpus `ptbr-intents-1` contém 2.048 mensagens sintéticas em português brasileiro, distribuídas em 16 intenções. As famílias de paráfrases são geradas a partir de `eval/synthetic-intents.txt`. A validação verifica duplicatas, cobertura por partição, origem, rótulos e o SHA-256 das linhas de teste congeladas. O treino usa dados sintéticos. Feedback exportado pode ser analisado na curadoria de um tenant, e a política de treinamento global admite exclusivamente o corpus sintético.

Execute a partir da raiz do VetorML. Use uma imagem de teste construída com o Dockerfile do projeto e que já contenha o modelo de embeddings fixado. O diretório de saída deve permitir escrita ao UID 10001 da imagem.

```sh
docker build --target test -t vetorml-api:test .
docker run --rm --network none --cpus 2 --memory 2g \
  -e OPENBLAS_NUM_THREADS=1 -e OMP_NUM_THREADS=1 \
  -v "$PWD/eval:/srv/vetorml/eval:ro" -v "$PWD/migrations:/srv/vetorml/migrations:ro" \
  -v "$VETORML_RESULTS_DIR:/results" vetorml-api:test \
  python eval/train_intents.py --version ptbr-1 --output /results/ptbr-1
```

Para reproduzir o corpus, use `build_intent_corpus.py` sobre uma cópia gravável de `synthetic-intents.txt`, em um diretório separado. Compare os hashes com os arquivos versionados. O script protege o JSONL existente contra sobrescrita.

O treino compara regressão logística e ridge sobre embeddings, TF-IDF de palavras e caracteres com ridge e a média dos sinais semântico e lexical. Algoritmo e limiares são escolhidos com o conjunto de validação. A comparação do motor em uso com o candidato no teste congelado vem em seguida. O manifesto inclui métricas por intenção, matriz de confusão, distribuição, hashes, versão de embeddings, algoritmos, política, data e consumo do treino.

## Revisão, ativação e rollback

A decisão de revisão é explícita. Use `python eval/review_model.py <diretório-do-candidato> approved --reviewer <identidade> --reason <justificativa>` no ambiente offline para registrar uma aprovação, ou troque `approved` por `rejected`. O diretório produzido pelo treino contém `model.json` e `manifest.json`. O registro de revisão é gravado uma vez e identifica por hash os arquivos revisados. O candidato `ptbr-1` ficou abaixo das metas de qualidade e permaneceu sem aprovação para ativação.

Depois de aprovação formal, o operador pode habilitar uma versão em ambiente autorizado. A revisão `0005_supervised_feedback` precisa estar instalada nesse ambiente. Monte `model.json` somente para leitura e configure `VETORML_SUPERVISED_ARTIFACT` com seu caminho dentro do container e `VETORML_SUPERVISED_SHA256` com o hash aprovado. No Compose, declare a montagem e as duas variáveis em um arquivo de sobreposição do serviço `api`. A API valida o hash configurado por esse operador e o formato, incluindo limites, dimensões e revisão de embeddings. Ela carrega o arquivo uma vez por configuração e processo. A configuração vazia usa o motor anterior. Erro de artefato ou inferência devolve fallback com revisão por degradação.

Para rollback, restaure o par anterior de montagem e hash, ou retire a montagem e as duas variáveis para voltar ao motor de regras e embeddings. Recrie apenas o processo da API e confira `/health`, `/ready`, `classifier_version` e o trace de classificação. A reversão do modelo preserva classificação, decisão e feedback históricos. A migração tem downgrade testado separadamente.

## Curadoria

A API grava feedback como pendente e com origem autenticada ainda não verificada. A classificação original, sua versão e as intenções originais ficam disponíveis pelo resultado associado. Quando informado, o `decision_trace_id` vincula a decisão original e sua política à mesma classificação e ao mesmo escopo, com permissão `decisions:read`. Um operador pode aprovar, rejeitar ou, após aprovação e verificação, marcar a incorporação em uma curadoria offline.

- Use `vetorml.cli feedback-review <id> --approve --reviewer <identidade>` após verificar a origem e o conteúdo. Use `--reject` para rejeitar.
- `vetorml.cli export-feedback --application <slug> --tenant <tenant>` exporta os registros aprovados, verificados e com texto de um único escopo.
- Use `feedback-review <id> --incorporate --reviewer <identidade>` depois de registrar a incorporação offline. O comando mantém uma trilha de auditoria.
- A promoção manual já existente, quando explicitamente solicitada na aprovação, adiciona um exemplo somente à intenção do próprio tenant.

O treino e a troca do artefato são operações separadas da API de feedback. A decisão do motor continua sendo uma sugestão que as aplicações consumidoras podem avaliar.

## Reprodução do ensaio HTTP

O programa `eval/load_intents.py` testa uma API iniciada por ele no loopback. Use PostgreSQL descartável com pgvector, provisionado com `db-init/` e sem portas publicadas. Inicie o container da API com `--network container:<id-do-banco-descartável>` para compartilhar o loopback. Monte os quatro arquivos de senha descartáveis em `/run/secrets`, mais o candidato em `/candidate:ro` e um diretório de saída gravável em `/results`. A senha de controle precisa estar disponível como `/run/secrets/postgres_password`. O controle revoga temporariamente conexões da credencial da API no banco isolado e encerra as sessões dessa credencial.

No container de teste, use `VETORML_DB_HOST=127.0.0.1`, `VETORML_DB_USER=vetorml_api`, `VETORML_DB_PASSWORD_FILE=/run/secrets/vetorml_api_password`, `VETORML_TEST_MIGRATOR_PASSWORD_FILE=/run/secrets/vetorml_migrator_password` e `VETORML_DISPOSABLE_LOAD_DB=1`. O comando a seguir configura a revisão e executa o ensaio. Ao encerrar, remova o banco descartável.

```sh
VETORML_DB_USER=vetorml_migrator \
  VETORML_DB_PASSWORD_FILE="$VETORML_TEST_MIGRATOR_PASSWORD_FILE" alembic upgrade head
python eval/load_intents.py /results/load.json /candidate
```
