"""Unit tests for payment security, multiple card storage, and interactive management."""
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch, MagicMock

from notifyseat.core.security import mask_card_number, encrypt_local_data, decrypt_local_data
from notifyseat.core.config import ConfigManager, AppConfig, PaymentConfig
from notifyseat.cli.interactive import interactive_add_card_wizard


class TestPaymentSecurityAndCards(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.config_path = Path(self.temp_dir.name) / "config.json"
        self.cfg_mgr = ConfigManager(self.config_path)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_security_card_masking_and_encryption(self):
        raw_card = "4543123456789012"
        masked = mask_card_number(raw_card)
        self.assertEqual(masked, "**** **** **** 9012")

        enc = encrypt_local_data(raw_card)
        self.assertNotEqual(enc, raw_card)
        dec = decrypt_local_data(enc)
        self.assertEqual(dec, raw_card)

        # CVV encryption
        cvv = "321"
        enc_cvv = encrypt_local_data(cvv)
        self.assertNotEqual(enc_cvv, cvv)
        self.assertEqual(decrypt_local_data(enc_cvv), cvv)

    def test_multiple_card_crud(self):
        cfg = self.cfg_mgr.get()
        self.assertFalse(cfg.payment.has_cards)
        self.assertIsNone(cfg.payment.default_card)

        # Add Card 1
        card1 = {
            "id": "1",
            "alias": "Maaş Kartım",
            "card_holder": "SAMPLE DEMIR",
            "card_number_masked": "**** **** **** 1111",
            "card_number_enc": encrypt_local_data("4543000000001111"),
            "expire_month": "12",
            "expire_year": "2028",
            "cvv_enc": encrypt_local_data("123"),
            "is_default": True
        }
        cfg.payment.saved_cards.append(card1)
        self.cfg_mgr.save(cfg)

        loaded_cfg = self.cfg_mgr.get()
        self.assertTrue(loaded_cfg.payment.has_cards)
        self.assertEqual(len(loaded_cfg.payment.saved_cards), 1)
        self.assertEqual(loaded_cfg.payment.default_card["alias"], "Maaş Kartım")

        # Add Card 2
        card2 = {
            "id": "2",
            "alias": "Bonus Kart",
            "card_holder": "SAMPLE DEMIR",
            "card_number_masked": "**** **** **** 2222",
            "card_number_enc": encrypt_local_data("5400000000002222"),
            "expire_month": "06",
            "expire_year": "2027",
            "cvv_enc": encrypt_local_data("999"),
            "is_default": False
        }
        loaded_cfg.payment.saved_cards.append(card2)
        self.cfg_mgr.save(loaded_cfg)

        # Switch default card to Card 2
        cfg_multi = self.cfg_mgr.get()
        self.assertEqual(len(cfg_multi.payment.saved_cards), 2)
        for c in cfg_multi.payment.saved_cards:
            c["is_default"] = (c["id"] == "2")
        self.cfg_mgr.save(cfg_multi)

        cfg_switched = self.cfg_mgr.get()
        self.assertEqual(cfg_switched.payment.default_card["alias"], "Bonus Kart")

        # Delete Card 1
        cfg_switched.payment.saved_cards = [c for c in cfg_switched.payment.saved_cards if c["id"] != "1"]
        self.cfg_mgr.save(cfg_switched)

        final_cfg = self.cfg_mgr.get()
        self.assertEqual(len(final_cfg.payment.saved_cards), 1)
        self.assertEqual(final_cfg.payment.saved_cards[0]["id"], "2")

    @patch("notifyseat.cli.interactive.prompt_text")
    @patch("getpass.getpass", return_value="456")
    def test_interactive_add_card_wizard(self, mock_getpass, mock_prompt):
        mock_prompt.side_effect = [
            "İş Bankası Maximum",  # alias
            "Sample Test",         # card holder
            "4543 1111 2222 3333", # card number with spaces
            "08",                  # month
            "2029"                 # year
        ]
        card = interactive_add_card_wizard(self.cfg_mgr)
        self.assertIsNotNone(card)
        self.assertEqual(card["alias"], "İş Bankası Maximum")
        self.assertEqual(card["card_holder"], "SAMPLE TEST")
        self.assertEqual(card["card_number_masked"], "**** **** **** 3333")
        self.assertTrue(card["is_default"])

        # Decrypt check
        decrypted_number = decrypt_local_data(card["card_number_enc"])
        self.assertEqual(decrypted_number, "4543111122223333")
        decrypted_cvv = decrypt_local_data(card["cvv_enc"])
        self.assertEqual(decrypted_cvv, "456")


if __name__ == "__main__":
    unittest.main()
