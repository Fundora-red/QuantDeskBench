import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ref_lib import CausalFeatureState, predict_vec


class Model:
    def initialize(self, config):
        self.model = json.loads(Path(__file__).with_name('weights.json').read_text())
        self.state = CausalFeatureState()

    def predict(self, observation):
        x = self.state.step(observation)
        return predict_vec(self.model, x)
