-- diagnostics.sql — consultas SÓ DE LEITURA para calibrar a Fase 2.
-- Rode no SQL Editor do Supabase. Nada aqui altera dado.
-- Colunas usadas: conferidas no código (app/core/db.py), não inventei nenhuma.

-- 1) Ritmo de ingestão: quantas ofertas entraram e como foram decididas (7 dias)
select coalesce(store_id, '(sem loja)') as loja,
       decision,
       count(*)                          as ofertas,
       min(received_at)::date            as primeira,
       max(received_at)::date            as ultima
  from offers
 where received_at >= now() - interval '7 days'
 group by 1, 2
 order by ofertas desc;

-- 2) Termômetro do extrator: ofertas sem loja reconhecida (encurtador/afiliado não resolvido)
select date_trunc('day', received_at)::date as dia,
       count(*) filter (where store_id is null) as sem_loja,
       count(*)                                 as total,
       round(100.0 * count(*) filter (where store_id is null) / greatest(count(*), 1), 1) as pct_sem_loja
  from offers
 where received_at >= now() - interval '14 days'
 group by 1
 order by 1 desc;

-- 2b) Amostra dos links que ficaram sem loja (para decidir se vale ligar UNSHORTEN_ENABLED)
select received_at::date as dia, store_id, left(url, 110) as url
  from offers
 where store_id is null
 order by received_at desc
 limit 25;

-- 3) Baseline: por que `reliable_products` continua 0?
--    Precisa de 5 amostras em 2 dias distintos (app_settings) e amostras fora de bug.
select p.canonical_key,
       p.canonical_name,
       count(*)                                        as amostras,
       count(distinct h.observed_at::date)             as dias_distintos,
       count(*) filter (where h.exclude_from_baseline) as excluidas_bug,
       min(h.price_cents) / 100.0                      as menor_preco,
       max(h.price_cents) / 100.0                      as maior_preco
  from price_history h
  join products p on p.id = h.product_id
 where h.observed_at >= now() - interval '30 days'
 group by 1, 2
 order by amostras desc, dias_distintos desc
 limit 40;

-- 3b) Quantos produtos atingiriam o critério hoje
select count(*) as produtos_com_historico,
       count(*) filter (where amostras >= 5 and dias >= 2) as confiaveis,
       count(*) filter (where amostras < 5 or dias < 2)    as ainda_insuficientes
  from (
        select h.product_id,
               count(*)                            as amostras,
               count(distinct h.observed_at::date) as dias
          from price_history h
         where h.observed_at >= now() - interval '30 days'
           and not h.exclude_from_baseline
         group by 1
       ) t;

-- 4) Fragmentação de produto: mesma marca com muitos produtos diferentes
--    (se um modelo aparece 3x com nomes quase iguais, o normalize está estourando)
select p.brand,
       count(*) as produtos
  from products p
 group by 1
 having count(*) >= 5
 order by produtos desc;

-- 4b) Nomes parecidos da mesma marca (revisão manual dos suspeitos)
select p.brand, p.canonical_key, p.canonical_name, p.created_at
  from products p
 where p.brand is not null
 order by p.brand, p.canonical_name
 limit 200;

-- 5) Mensagens gravadas: o que o pipeline fez com elas
select process_status, count(*) as mensagens, max(received_at) as ultima
  from raw_messages
 where received_at >= now() - interval '7 days'
 group by 1
 order by mensagens desc;

-- 6) Alertas gerados (Fase 2 = só log + linha em alerts)
select kind, severity, count(*) as alertas, max(created_at) as ultimo
  from alerts
 group by 1, 2
 order by alertas desc;

-- 7) Estado do aprendizado
select * from v_learning_status;
