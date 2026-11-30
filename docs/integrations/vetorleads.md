# Integração do VetorLeads com o VetorML

O VetorLeads acessa `http://vetorml-api:8000` pela rede privada. Cadastre uma credencial da aplicação `vetorleads` com os tenants autorizados e as permissões `decisions:evaluate` e `classification:classify`. A aplicação é derivada da credencial Bearer. O consumidor envia o tenant autorizado em `X-Tenant-ID`. Ative `decisions:read`, `decisions:feedback` e `classification:feedback` conforme a necessidade. A recuperação de evidências requer `knowledge:search` e acesso às bases.

## Avaliação em shadow mode

Execute a avaliação em uma fila do consumidor e use o resultado exclusivamente para acompanhamento. Deixe o fluxo normal da mensagem seguir independentemente do resultado ou da disponibilidade do VetorML. O VetorML grava a classificação e a decisão no próprio banco. O consumidor pode coletar o identificador e métricas em seu destino de observabilidade, com acesso restrito. Qualquer ação sobre mensagens permanece sob autorização e execução do VetorLeads.

Exemplo para um job Laravel. A chave deve permanecer estável entre reenvios de uma mesma avaliação e mudar quando seu conteúdo ou versão funcional mudar.

```php
use Illuminate\Http\Client\ConnectionException;
use Illuminate\Support\Facades\Http;

try {
    $response = Http::baseUrl(config('services.vetorml.url'))
        ->withToken(config('services.vetorml.token'))
        ->acceptJson()
        ->withHeaders([
            'X-Tenant-ID' => $tenantId,
            'X-Request-ID' => $correlationId,
            'Idempotency-Key' => hash('sha256', 'shadow:v1:' . $messageId),
        ])
        ->connectTimeout(1)
        ->timeout(3)
        ->post('/v1/decisions/evaluate', [
            'message' => $messageText,
            'channel' => 'whatsapp',
            'language' => 'pt-BR',
        ]);
} catch (ConnectionException $exception) {
    // Registre a indisponibilidade e deixe a política da fila decidir o reenvio.
    return;
}

if ($response->successful()) {
    $decision = $response->json();
    // Use trace_id, strategy e needs_review apenas para acompanhamento.
}
```

A decisão inclui intenção e pontuação, estratégias, necessidade de revisão, referências e versões de política e classificador. Use `GET /v1/decisions/{trace_id}` para consultar com as permissões vigentes. Um `404` também pode indicar que uma referência deixou de estar disponível. Trate `401/403` como problemas de credencial ou escopo, `409` como conflito de chave, `413/422` como erro de entrada e `429/5xx` como falhas potencialmente transitórias. Reenvie somente falhas transitórias com atraso limitado e a mesma chave e payload. Os tempos do exemplo devem ser validados no ambiente consumidor.

## Feedback e curadoria

Envie `POST /v1/decisions/{trace_id}/feedback` com `rating` igual a `helpful`, `unhelpful`, `incorrect` ou `escalation_needed`. Para corrigir a intenção, use `POST /v1/classification/feedback` com o `classification_trace_id` retornado pela decisão no campo `trace_id`, `is_correct` e `correct_intents`. O contrato detalhado está no [OpenAPI](../openapi.json).

O vínculo entre classificação e decisão permite recuperar a intenção prevista, os rótulos corrigidos, a estratégia original e as versões do classificador e da política. O cliente autenticado identifica a origem técnica do feedback. Para um conjunto supervisionado, a curadoria precisa registrar resultado esperado, origem humana ou operacional e confiabilidade em campos normalizados no conjunto de curadoria. Avaliação da decisão e correção de intenção têm granularidades diferentes. Guarde texto somente com base de tratamento e política de retenção aprovadas. Revise rótulos, separe as amostras por conversa entre treino e validação e versione o manifesto com as versões correspondentes. O feedback individual fica disponível para curadoria sem alterar o motor em execução.
