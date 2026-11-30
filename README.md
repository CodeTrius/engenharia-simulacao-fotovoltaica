# solarbr

Simulação de sistemas fotovoltaicos, com dados e regras do Brasil.
Motor sobre pvlib. Telhado e usina em solo.

```bash
pip install -r requirements.txt
streamlit run app.py
python testes.py          # 20 testes de regressão
```

## O que já funciona

| Etapa | Modelo |
|---|---|
| Posição solar | NREL SPA (via pvlib) |
| Transposição — telhado | Perez |
| Transposição — solo | Infinite sheds (sombreamento entre fileiras) |
| IAM | ASHRAE, direto e difuso separados |
| Temperatura de célula | Faiman |
| Curva do módulo | De Soto (datasheet) ou PVsyst (arquivo PAN) |
| Inversor | Curva do OND, ou PVWatts a partir de η ponderada |
| Perdas | Sujeira, mismatch, cabo CC/CA, LID, indisponibilidade, trafo |

Saída horária com todas as etapas intermediárias preservadas, cascata de
perdas, balanço mensal, exportação CSV.

## O que falta

**`meteo.carregar_labren()`** — hoje levanta `NotImplementedError`.
O Atlas Brasileiro publica médias mensais e diárias, não série horária.
Falta: localizar ponto de grade, gerar série diária sintética
(Aguiar & Collares-Pereira, Markov de Kt), desagregar para horário.
Enquanto isso, o app usa PVGIS.

**`componentes.importar_inmetro()`** — mapear as colunas da tabela do
INMETRO para `ajustar_desoto()`. As colunas mudam entre edições, então
não dá para escrever às cegas.

**Camada tarifária** — Lei 14.300, SCEE, Fio B escalonado, Grupo A × B,
tarifa por distribuidora. Modele como **tabela com vigência**
(`{regra, válida_de, válida_até}`), nunca `if` no código: a data de
conexão da usina define qual regime se aplica a ela, e um sistema de 2022
segue regra diferente de um de 2026. Confira os valores contra as
resoluções ANEEL vigentes na hora de implementar.

**Sombreamento próximo** — nada além de fileiras. Para telhado, o caso
real é caixa d'água, platibanda e poste vizinho.

## Armadilhas que já custaram tempo

**Meia-célula.** Módulo de 144 meias-células tem **72 células em série**
eletricamente. Colocar 144 faz o ajuste convergir para `R_s` negativo e o
sistema gerar 0 kWh sem explicação. Há checagem em `ajustar_desoto` que
barra Voc/célula fora de 0,50–0,80 V.

**`fit_desoto` não converge com o chute padrão.** O solver do pvlib não
tem restrição de sinal e diverge em boa parte dos módulos modernos de alta
potência. `_fit_desoto_multistart` varre 288 chutes iniciais até achar
solução física. Se nenhum servir, o erro diz o que conferir.

**Fuso horário.** Etc/GMT+3 é UTC−3 — o sinal é invertido, é da norma
POSIX. Errar isso desloca a curva diária e o anual não denuncia.

**Timestamp no meio do intervalo.** A posição solar é calculada em
HH:30, não HH:00, porque a irradiância horária representa a média da hora.
Sem isso, aparece viés sistemático manhã/tarde.

**Solo e telhado não são comparáveis diretamente.** Infinite sheds usa
Hay-Davies; telhado usa Perez. Mesmo com GCR baixo há ~3 % de diferença
entre os dois modos — é diferença de modelo de transposição, não física.

**`singlediode` só roda acima de 1 W/m².** Abaixo disso não há solução
numérica estável e a energia é nula de qualquer forma.

## Estrutura

```
solarbr/
  meteo.py         ingestão: PVGIS, CSV, INMET, sintética · hooks LABREN
  componentes.py   PAN/OND, ajuste De Soto, banco SQLite · hook INMETRO
  motor.py         pipeline de simulação, resumo, cascata de perdas
app.py             interface Streamlit
testes.py          regressão
```

## Sobre validação

O motor não tem referência externa embutida — foi decisão de projeto.
Os testes em `testes.py` checam coerência interna e física: Norte rende
mais que Sul no hemisfério sul, inclinado rende mais que horizontal,
GCR alto perde energia, potência CA nunca passa da nominal, PR na faixa
plausível.

Isso pega bug grosseiro, não pega viés de 5 % num modelo. Se em algum
momento quiser fechar essa lacuna, o caminho mais barato é rodar o mesmo
TMY num sistema real com geração medida e comparar o mensal.
