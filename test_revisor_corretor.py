import csv
import json
import tempfile
import unittest
from pathlib import Path

from revisor_corretor import CorrectionStore, INFERENCE_FIELD, StoreError


HEADERS = [
    "descricao_produto",
    "Categoria",
    "Marca",
    "Modelo",
    "Ano",
    "Estado de uso",
    "Chassi",
    "Motor",
    "Numero_serie",
]


class CorrectionStoreTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp_dir.name)
        self.source = self.directory / "origem.tsv"
        self.output = self.directory / "corrigida.tsv"
        self.state = self.directory / "estado.json"
        with self.source.open("w", encoding="utf-8", newline="") as destination:
            writer = csv.DictWriter(destination, fieldnames=HEADERS, delimiter="\t")
            writer.writeheader()
            writer.writerow(
                {
                    "descricao_produto": "ESCAVADEIRA MARCA ACME MODELO X1",
                    "Categoria": "ESCAVADEIRA",
                    "Marca": "ACME",
                    "Modelo": "X1",
                }
            )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_salva_correcao_em_arquivo_separado(self):
        store = CorrectionStore(self.source, self.output, self.state)
        payload = store.get(0)
        payload["registro"]["Marca"] = "MARCA ACME"
        payload["spans"] = {"Marca": {"start": 11, "end": 21}}
        payload["status"] = "atencao"

        updated = store.update(0, payload)

        self.assertTrue(self.output.exists())
        self.assertEqual(updated["registro"]["Marca"], "MARCA ACME")
        self.assertEqual(updated["estado"]["status"], "atencao")
        self.assertIn("MARCA ACME", self.output.read_text(encoding="utf-8"))
        self.assertNotIn("\tMARCA ACME\t", self.source.read_text(encoding="utf-8"))
        metadata = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual(metadata["registros"][0]["spans"]["Marca"]["start"], 11)

    def test_preenche_marcador_quando_nenhum_dado_foi_inferido(self):
        store = CorrectionStore(self.source, self.output, self.state)

        store.summary("correcao")

        with self.output.open("r", encoding="utf-8", newline="") as source:
            row = next(csv.DictReader(source, delimiter="\t"))
        self.assertEqual(row[INFERENCE_FIELD], "00000000")

    def test_salva_ano_e_numero_de_serie_como_inferidos(self):
        store = CorrectionStore(self.source, self.output, self.state)
        payload = store.get(0)
        payload["registro"]["Ano"] = "2020"
        payload["registro"]["Numero_serie"] = "123456"
        payload["registro"][INFERENCE_FIELD] = "00010001"

        updated = store.update(0, payload)

        self.assertEqual(updated["registro"][INFERENCE_FIELD], "00010001")
        with self.output.open("r", encoding="utf-8", newline="") as source:
            row = next(csv.DictReader(source, delimiter="\t"))
        self.assertEqual(row[INFERENCE_FIELD], "00010001")

    def test_limpar_campo_remove_marcador_e_origem_da_inferencia(self):
        store = CorrectionStore(self.source, self.output, self.state)
        payload = store.get(0)
        payload["registro"]["Ano"] = "2020"
        payload["registro"][INFERENCE_FIELD] = "00010000"
        payload["origens_inferencia"] = {"Ano": {"start": 0, "end": 10}}
        store.update(0, payload)

        payload = store.get(0)
        payload["registro"]["Ano"] = ""
        # Mesmo que um cliente antigo envie o bit anterior, o servidor deve
        # manter a máscara coerente com o campo agora vazio.
        payload["registro"][INFERENCE_FIELD] = "00010000"
        updated = store.update(0, payload)

        self.assertEqual(updated["registro"][INFERENCE_FIELD], "00000000")
        self.assertNotIn("Ano", updated["estado"]["origens_inferencia"])

    def test_migra_arquivo_corrigido_sem_coluna_de_inferencia(self):
        self.output.write_text(self.source.read_text(encoding="utf-8"), encoding="utf-8")

        CorrectionStore(self.source, self.output, self.state)

        with self.output.open("r", encoding="utf-8", newline="") as source:
            reader = csv.DictReader(source, delimiter="\t")
            row = next(reader)
        self.assertIn(INFERENCE_FIELD, reader.fieldnames)
        self.assertEqual(row[INFERENCE_FIELD], "00000000")

    def test_rejeita_marcador_de_inferencia_invalido(self):
        store = CorrectionStore(self.source, self.output, self.state)
        payload = store.get(0)
        payload["registro"][INFERENCE_FIELD] = "001"

        with self.assertRaisesRegex(StoreError, "8 dígitos"):
            store.update(0, payload)

    def test_descarta_span_fora_do_texto(self):
        store = CorrectionStore(self.source, self.output, self.state)
        payload = store.get(0)
        payload["spans"] = {"Marca": {"start": 10, "end": 999}}

        updated = store.update(0, payload)

        self.assertEqual(updated["estado"]["spans"], {})

    def test_categoria_nao_pode_ser_associada_a_trecho_livre(self):
        store = CorrectionStore(self.source, self.output, self.state)
        payload = store.get(0)
        payload["spans"] = {"Categoria": {"start": 0, "end": 10}}

        updated = store.update(0, payload)

        self.assertEqual(updated["estado"]["spans"], {})

    def test_migra_antigo_marcador_para_atencao(self):
        self.state.write_text(
            json.dumps({"versao": 1, "registros": [{"status": "corrigir", "spans": {}}]}),
            encoding="utf-8",
        )

        store = CorrectionStore(self.source, self.output, self.state)

        self.assertEqual(store.get(0)["estado"]["status"], "atencao")

    def test_persiste_varios_comentarios_e_permite_remocao(self):
        store = CorrectionStore(self.source, self.output, self.state)
        payload = store.get(0)
        payload["comentarios"] = [
            {"texto": "Primeiro comentário", "autor": "corretor"},
            {"texto": "Segundo comentário", "autor": "revisor"},
        ]

        store.update(0, payload)
        reopened = CorrectionStore(self.source, self.output, self.state)
        data = reopened.get(0)
        self.assertEqual(
            data["estado"]["comentarios"],
            [
                {"texto": "Primeiro comentário", "autor": "corretor"},
                {"texto": "Segundo comentário", "autor": "revisor"},
            ],
        )

        data["comentarios"] = [
            {"texto": "Segundo comentário", "autor": "revisor"}
        ]
        updated = reopened.update(0, data)
        self.assertEqual(
            updated["estado"]["comentarios"],
            [{"texto": "Segundo comentário", "autor": "revisor"}],
        )

    def test_persiste_criterios_numerados_com_autoria(self):
        store = CorrectionStore(self.source, self.output, self.state)
        payload = store.get(0)
        payload["criterios"] = [
            {"texto": "Critério de marca", "autor": "corretor"},
            {"texto": "Critério de modelo", "autor": "revisor"},
        ]

        updated = store.update(0, payload)
        reopened = CorrectionStore(self.source, self.output, self.state)

        self.assertEqual(updated["estado"]["criterios"], payload["criterios"])
        self.assertEqual(
            reopened.get(0)["estado"]["criterios"], payload["criterios"]
        )
        metadata = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual(metadata["criterios"], payload["criterios"])
        self.assertNotIn("criterios", metadata["registros"][0])

    def test_migra_criterios_presos_a_um_registro_para_lista_global(self):
        legacy_criteria = [
            {"texto": "Critério legado", "autor": "corretor"},
        ]
        self.state.write_text(
            json.dumps(
                {
                    "versao": 2,
                    "registros": [
                        {
                            "status": "pendente",
                            "spans": {},
                            "comentarios": [],
                            "criterios": legacy_criteria,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

        store = CorrectionStore(self.source, self.output, self.state)

        self.assertEqual(store.get(0)["estado"]["criterios"], legacy_criteria)

    def test_mantem_valor_original_disponivel_apos_correcao(self):
        store = CorrectionStore(self.source, self.output, self.state)
        payload = store.get(0)
        payload["registro"]["Marca"] = "OUTRA"
        store.update(0, payload)

        reopened = CorrectionStore(self.source, self.output, self.state)
        data = reopened.get(0)

        self.assertEqual(data["registro"]["Marca"], "OUTRA")
        self.assertEqual(data["registro_original"]["Marca"], "ACME")

    def test_revisao_exige_arquivo_de_correcao(self):
        store = CorrectionStore(self.source, self.output, self.state)

        with self.assertRaisesRegex(StoreError, "arquivo de correção"):
            store.get(0, "revisao")

        payload = store.get(0, "correcao")
        payload["registro"]["Marca"] = "CORRIGIDA"
        store.update(0, payload, "correcao")
        reviewed = store.get(0, "revisao")
        self.assertEqual(reviewed["registro"]["Marca"], "CORRIGIDA")
        self.assertEqual(reviewed["registro_original"]["Marca"], "CORRIGIDA")

        reviewed["registro"]["Marca"] = "REVISADA"
        store.update(0, reviewed, "revisao")
        after_review = store.get(0, "revisao")
        self.assertEqual(after_review["registro"]["Marca"], "REVISADA")
        self.assertEqual(after_review["registro_original"]["Marca"], "CORRIGIDA")
        self.assertEqual(store.get(0, "correcao")["registro"]["Marca"], "CORRIGIDA")
        self.assertTrue((self.directory / "revisada.tsv").is_file())
        self.assertTrue((self.directory / "revisada.tsv.estado.json").is_file())

    def test_json_revisado_copia_comentarios_do_corretor_e_adiciona_revisor(self):
        store = CorrectionStore(self.source, self.output, self.state)
        corrected = store.get(0, "correcao")
        corrected["comentarios"] = [
            {"texto": "Comentário do corretor", "autor": "corretor"}
        ]
        store.update(0, corrected, "correcao")

        reviewed = store.get(0, "revisao")
        reviewed["comentarios"] = list(reviewed["estado"]["comentarios"])
        reviewed["comentarios"].append(
            {"texto": "Comentário do revisor", "autor": "revisor"}
        )
        store.update(0, reviewed, "revisao")

        corrected_metadata = json.loads(self.state.read_text(encoding="utf-8"))
        reviewed_metadata = json.loads(
            (self.directory / "revisada.tsv.estado.json").read_text(encoding="utf-8")
        )
        self.assertEqual(
            corrected_metadata["registros"][0]["comentarios"],
            [{"texto": "Comentário do corretor", "autor": "corretor"}],
        )
        self.assertEqual(
            reviewed_metadata["registros"][0]["comentarios"],
            [
                {"texto": "Comentário do corretor", "autor": "corretor"},
                {"texto": "Comentário do revisor", "autor": "revisor"},
            ],
        )

    def test_checagem_de_inferencia_compara_original_e_corrigido(self):
        store = CorrectionStore(self.source, self.output, self.state)
        corrected = store.get(0, "correcao")
        corrected["registro"]["Ano"] = "2020"
        store.update(0, corrected, "correcao")

        checked = store.get(0, "inferencia")

        self.assertEqual(checked["registro_original"]["Ano"], "")
        self.assertEqual(checked["registro"]["Ano"], "2020")
        self.assertEqual(checked["resumo"]["candidatos_inferencia"], 1)
        self.assertEqual(checked["resumo"]["inferencias_marcadas"], 0)

    def test_checagem_de_inferencia_altera_apenas_marcador(self):
        store = CorrectionStore(self.source, self.output, self.state)
        store.summary("correcao")
        checked = store.get(0, "inferencia")
        checked["registro"]["Marca"] = "ALTERAÇÃO INDEVIDA"
        checked["registro"][INFERENCE_FIELD] = "01000000"

        updated = store.update(0, checked, "inferencia")

        self.assertEqual(updated["registro"]["Marca"], "ACME")
        self.assertEqual(updated["registro"][INFERENCE_FIELD], "01000000")

    def test_checagem_persiste_origem_da_inferencia_na_descricao(self):
        store = CorrectionStore(self.source, self.output, self.state)
        store.summary("correcao")
        checked = store.get(0, "inferencia")
        checked["origens_inferencia"] = {"Marca": {"start": 18, "end": 22}}

        updated = store.update(0, checked, "inferencia")
        reopened = CorrectionStore(self.source, self.output, self.state)

        self.assertEqual(
            updated["estado"]["origens_inferencia"]["Marca"],
            {"start": 18, "end": 22},
        )
        self.assertEqual(
            reopened.get(0, "inferencia")["estado"]["origens_inferencia"]["Marca"],
            {"start": 18, "end": 22},
        )

    def test_checagem_de_inferencia_da_revisao_compara_corrigido_e_revisado(self):
        store = CorrectionStore(self.source, self.output, self.state)
        store.summary("correcao")
        reviewed = store.get(0, "revisao")
        reviewed["registro"]["Ano"] = "2020"
        store.update(0, reviewed, "revisao")

        checked = store.get(0, "inferencia_revisao")

        self.assertEqual(checked["registro_original"]["Ano"], "")
        self.assertEqual(checked["registro"]["Ano"], "2020")
        self.assertEqual(checked["resumo"]["candidatos_inferencia"], 1)
        self.assertIn("revisada.tsv", checked["resumo"]["arquivo_saida"])

        checked["registro"][INFERENCE_FIELD] = "00010000"
        checked["origens_inferencia"] = {"Ano": {"start": 0, "end": 10}}
        updated = store.update(0, checked, "inferencia_revisao")

        self.assertEqual(updated["registro"][INFERENCE_FIELD], "00010000")
        self.assertEqual(
            updated["estado"]["origens_inferencia"]["Ano"],
            {"start": 0, "end": 10},
        )
        self.assertEqual(
            store.get(0, "correcao")["registro"][INFERENCE_FIELD],
            "00000000",
        )

    def test_checagem_de_inferencia_da_revisao_tem_checkpoint_separado(self):
        with self.source.open("a", encoding="utf-8", newline="") as destination:
            writer = csv.DictWriter(destination, fieldnames=HEADERS, delimiter="\t")
            writer.writerow({"descricao_produto": "SEGUNDO REGISTRO"})
        store = CorrectionStore(self.source, self.output, self.state)
        store.summary("correcao")
        store.set_progress("inferencia", 1, set_checkpoint=True)
        self.assertEqual(store.summary("inferencia_revisao")["indice_atual"], 0)

        store.set_progress("inferencia_revisao", 1, set_checkpoint=True)

        self.assertEqual(store.summary("inferencia_revisao")["indice_atual"], 1)
        self.assertEqual(store.summary("revisao")["indice_atual"], 0)
        self.assertEqual(store.summary("inferencia")["indice_atual"], 1)

        reopened = CorrectionStore(self.source, self.output, self.state)
        self.assertEqual(reopened.summary("inferencia_revisao")["indice_atual"], 1)

    def test_arquivo_de_correcao_contem_todos_os_registros(self):
        with self.source.open("a", encoding="utf-8", newline="") as destination:
            writer = csv.DictWriter(destination, fieldnames=HEADERS, delimiter="\t")
            writer.writerow({"descricao_produto": "SEGUNDO REGISTRO", "Categoria": "-"})
        store = CorrectionStore(self.source, self.output, self.state)

        store.summary("correcao")

        with self.output.open("r", encoding="utf-8", newline="") as source:
            rows = list(csv.DictReader(source, delimiter="\t"))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1]["descricao_produto"], "SEGUNDO REGISTRO")

    def test_persiste_posicao_e_liberacao_do_ultimo_registro(self):
        with self.source.open("a", encoding="utf-8", newline="") as destination:
            writer = csv.DictWriter(destination, fieldnames=HEADERS, delimiter="\t")
            writer.writerow({"descricao_produto": "SEGUNDO REGISTRO", "Categoria": "-"})
        store = CorrectionStore(self.source, self.output, self.state)
        store.summary("correcao")

        summary = store.set_progress("correcao", 1, reached_last_manually=False)
        self.assertEqual(summary["indice_atual"], 0)
        self.assertFalse(summary["ultimo_liberado"])

        store.set_progress("correcao", 1, set_checkpoint=True)
        store.set_progress("correcao", 1, reached_last_manually=True)
        reopened = CorrectionStore(self.source, self.output, self.state)
        resumed = reopened.summary("correcao")
        self.assertEqual(resumed["indice_atual"], 1)
        self.assertTrue(resumed["ultimo_liberado"])

    def test_checkpoint_automatico_mantem_maior_registro_visitado(self):
        with self.source.open("a", encoding="utf-8", newline="") as destination:
            writer = csv.DictWriter(destination, fieldnames=HEADERS, delimiter="\t")
            writer.writerow({"descricao_produto": "SEGUNDO REGISTRO", "Categoria": "-"})
        store = CorrectionStore(self.source, self.output, self.state)
        store.summary("correcao")

        automatic = store.set_progress(
            "correcao", 0, set_checkpoint=True, checkpoint_mode="automatico"
        )
        self.assertTrue(automatic["checkpoint_automatico"])
        advanced = store.set_progress("correcao", 1)
        self.assertEqual(advanced["indice_atual"], 1)
        returned = store.set_progress("correcao", 0)
        self.assertEqual(returned["indice_atual"], 1)

        reopened = CorrectionStore(self.source, self.output, self.state)
        persisted = reopened.summary("correcao")
        self.assertTrue(persisted["checkpoint_automatico"])
        fixed = reopened.set_progress(
            "correcao", 0, set_checkpoint=True, checkpoint_mode="fixo"
        )
        self.assertFalse(fixed["checkpoint_automatico"])
        self.assertEqual(fixed["indice_atual"], 0)

    def test_exige_colunas_da_extracao(self):
        invalid = self.directory / "invalido.tsv"
        invalid.write_text("descricao_produto\ntexto\n", encoding="utf-8")
        with self.assertRaises(StoreError):
            CorrectionStore(invalid, self.output, self.state)


if __name__ == "__main__":
    unittest.main()
